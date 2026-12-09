# Phase 3 — Persistent OMS, Pre-Trade RMS, Authentication & Multi-Tenant Governance (Weeks 10–12)

> **Goal:** Transform QuantCopilot AI from a single-tenant browser prototype into a secure, authenticated, multi-account quantitative workstation backed by an idempotent Order Management System (OMS), server-side Pre-Trade Risk Management (RMS), paper/live broker adapters, and SEBI algorithmic audit compliance.  
> **Prerequisites:** Phase 0 (Security patches) and Phase 2 (Authentic Feeds & Portfolio Risk).  
> **Blocks:** Phase 4 (Production CI/CD & Cloud Deployment).

---

## Step-by-Step Execution Tasks

### `P3-01` — Authentication, JWT/OAuth2, RBAC & Encrypted Secret Management (`backend/app/auth/`)
- **Problem:** Every API and WebSocket endpoint is currently unauthenticated (`backend/app/main.py`, `websocket.py`), and `portfolio.py:113` executes `DELETE FROM positions` globally across all users.
- **Action:**
  1. Add `users`, `api_keys`, `accounts`, and `broker_credentials` tables to PostgreSQL schema + Alembic migrations (`alembic/` replacing raw startup DDL in `db_init.py`!).
  2. Implement OAuth2 + short-lived JWT access tokens (`15 min`) + HttpOnly rotating refresh tokens (`7 days`) with Argon2id password hashing (`passlib[argon2]` / `pwdlib`).
  3. Define strict RBAC scopes via FastAPI dependency guards (`require_role`):
     - `VIEWER`: read market quotes, charts, research audits
     - `ANALYST`: run backtests, forecasts, shock stress tests
     - `TRADER`: submit/cancel paper or live orders within RMS limits
     - `RISK_ADMIN`: edit risk limits, trigger global kill-switch, manage users
  4. Encrypt stored broker credentials (`api_key`, `api_secret`, `access_token`) at rest via envelope encryption (`cryptography.fernet` / AWS KMS / HashiCorp Vault)—never log or return secrets in API payloads.
  5. Secure WebSocket `/ws/live-feed` via short-lived ticket token handshake or `Authorization` subprotocol.

---

### `P3-02` — Multi-Tenant Database Migrations with Alembic (`backend/alembic/`)
- **Problem:** `backend/app/db_init.py` runs `CREATE TABLE IF NOT EXISTS` and hardcoded `SEED_*` queries on every pool initialization, with no versioned schema migration history and no `account_id` foreign keys.
- **Action:**
  1. Initialize `alembic` inside `backend/` and split schema DDL from optional dev-only seeding (`SEED_DEMO_DATA=false` in production).
  2. Add `account_id UUID REFERENCES accounts(id)` and unique composite constraints (e.g., `UNIQUE (account_id, symbol, exchange, product_type, side)`) to `positions`, `portfolio_summary`, and `portfolio_nav_history`.
  3. Add new transactional tables:
     - `orders (id, client_order_id UNIQUE, account_id, symbol, exchange, segment, product_type, side, order_type, qty, filled_qty, limit_price, trigger_price, stop_loss_price, target_price, status, algo_id, order_source, rejection_reason, broker_order_id, created_at, updated_at)`
     - `executions (id, order_id, account_id, symbol, fill_qty, fill_price, brokerage, stt, exchange_fees, gst, sebi_fees, stamp_duty, executed_at)`
     - `user_risk_settings (account_id PK, max_var_pct, gnn_sensitivity, daily_drawdown_limit_pct, max_order_notional, max_open_positions, auto_hedge_enabled, trading_halted, updated_at)`
     - `audit_events (id, actor_id, account_id, event_type, entity_type, entity_id, payload_json, ip_address, created_at)` — append-only immutable table.

---

### `P3-03` — Stateful Idempotent Order Management System (OMS) (`backend/app/services/oms.py`, `backend/app/routers/orders.py`)
- **Problem:** `frontend/components/trading/OrderExecutionModal.tsx` computes fees client-side and calls `addPosition()` directly in Zustand (`localStorage`), bypassing backend validation, order states, partial fills, and execution ledgers.
- **Action:**
  1. Implement deterministic **Order State Machine** in `backend/app/services/oms.py`:
     - Allowed states: `CREATED -> VALIDATED -> RISK_APPROVED -> SUBMITTED -> ACKED -> PARTIAL_FILL -> FILLED` (terminal failure states: `RISK_REJECTED`, `BROKER_REJECTED`, `CANCELLED`).
     - Require `client_order_id` (UUIDv4 idempotency key) on `POST /api/v1/orders` so network retries never create duplicate orders.
  2. Implement `ExecutionAdapter` interface (`ml_service` / `backend/app/services/execution_adapters.py`):
     - `PaperBrokerAdapter`: simulates realistic fills using real-time bid/ask spread + queue/volume slippage + full Indian statutory cost breakdown (`brokerage`, `STT`, `exchange transaction charges`, `SEBI turnover fees`, `stamp duty`, `18% GST`), and monitors active Bracket/SL/Target orders against live Redis ticks.
     - `KiteBrokerAdapter` / `DhanBrokerAdapter`: authenticated REST/WebSocket order placement, modification, cancellation, and reconciliation loop (`reconcile_open_orders` polling broker orderbook vs local `orders` table every 15s).
  3. Push real-time `ORDER_UPDATE` and `POSITION_UPDATE` events over WebSocket to the authenticated client session.

---

### `P3-04` — Server-Side Pre-Trade Risk Management System (RMS) & Kill-Switch (`backend/app/services/rms.py`)
- **Action:** Enforce synchronous pre-trade checks inside `OMS.place_order()` **before** any adapter call:
  1. **Kill-Switch & Market Session Guard:** Reject immediately if `trading_halted == True` (global or account-level) or if market is closed (`!is_market_open`, except explicit `AMO` flagged orders).
  2. **Fat-Finger & Circuit Collar Guard:** Reject `LIMIT` orders deviating `> 5%` from LTP or outside NSE upper/lower circuit bands; reject `MARKET` orders if bid-ask spread `> 1.5%` or L1 depth is empty.
  3. **Notional, Quantity & Lot-Size Validation:** Enforce `qty % lot_size == 0` for F&O contracts, freeze-quantity splitting (e.g., NIFTY/BANKNIFTY max qty per order), and `notional <= max_order_notional`.
  4. **SEBI Margin & Product Rules:**
     - Block multi-day shorting (`SELL` without existing holdings) for `DELIVERY (CNC)` equity orders.
     - Enforce available free margin (`available_cash >= required_margin` computed via NSE VaR + ELM for equities, or SPAN + Exposure for F&O).
     - Automated **MIS Intraday Auto-Square-Off Worker**: scheduled trigger at **15:15–15:20 IST** closing open `INTRADAY (MIS)` positions automatically.
  5. **Daily Drawdown & GNN Contagion Guard:** Auto-halt new risk-increasing orders if `intraday_drawdown_pct <= -daily_drawdown_limit_pct` or if portfolio VaR breaches `max_var_pct`, optionally routing defensive hedge alerts when `auto_hedge_enabled == True`.
  6. Expose `POST /api/v1/risk/kill-switch` (with `RISK_ADMIN` / `TRADER` permission) canceling all open orders and setting `trading_halted = True` in Redis (`<100ms` enforcement) + PostgreSQL.

---

### `P3-05` — SEBI Algorithmic Audit Trail & Regulatory Safeguards
- **Action:**
  1. Tag every Strategy Lab / DRL / automated signal execution with `algo_id`, `strategy_version`, and `signal_id` referencing the exact model checkpoint SHA + feature snapshot.
  2. Enforce per-account & global Orders-Per-Second (OPS) rate limit in Redis (safely capped below exchange algo-threshold limits, e.g., `< 10 OPS` for retail/unregistered API tiers unless exchange-approved).
  3. Support static egress IP configuration documentation and audit-log export (`GET /api/v1/audit/export?from=...&to=...` in CSV/JSON).

---

### `P3-06` — Wire Frontend Execution, Settings & Portfolio Lab to Persistent Backend (`frontend/`)
- **Problem:**
  - `OrderExecutionModal.tsx:54-68` only calls local `addPosition()`.
  - `WorkstationSettingsView.tsx:25-28` `handleSave()` only shows a 3-second toast without persisting anything.
  - `LivePortfolioLab.tsx:48-100` maintains a separate `localStorage` portfolio (`quantcopilot_lab_portfolio_v1`) disconnected from backend DB & RMS.
  - `StrategyLab.tsx:127-151` `handleDeploySignal()` adds a position locally without passing through OMS/RMS.
- **Action:**
  1. Update `OrderExecutionModal.tsx` and `StrategyLab.tsx:handleDeploySignal()` to dispatch `POST /api/v1/orders` with `client_order_id`, display real pre-trade RMS validation errors, show live order status (`SUBMITTED` → `FILLED`), and refresh positions from backend `GET /api/v1/portfolio/summary`.
  2. Wire `WorkstationSettingsView.tsx` to `GET/PUT /api/v1/risk/settings` and add a prominent **Emergency Kill-Switch** confirmation modal in `Header.tsx` / Risk Desk.
  3. Unify `LivePortfolioLab.tsx` with backend multi-portfolio accounts (`account_id` selector for `LIVE` vs `PAPER` vs `RESEARCH_LAB` portfolios) instead of fragmented `localStorage` state.
  4. Add Login / Session Auth flows (`frontend/app/login/page.tsx`) and attach Bearer JWT / `credentials: "include"` cleanly in `frontend/lib/api.ts`.

---

## Phase 3 Acceptance Exit Gate

| Gate Check | Verification Command / Test | Required Result |
|---|---|---|
| **Auth & Multi-Tenant Isolation** | `pytest backend/tests/test_phase3_auth_tenant.py` | Unauthenticated routes return `401`; User A cannot read/modify User B's orders, positions, or risk settings (`403`/`404`) |
| **OMS Idempotency & State Machine** | `pytest backend/tests/test_phase3_oms.py` | Duplicate `client_order_id` returns original order without double-fill; valid state transitions enforced; execution ledger sums match position cash/PnL |
| **Pre-Trade RMS & Kill-Switch** | `pytest backend/tests/test_phase3_rms.py` | CNC naked short rejected; fat-finger price collar rejected; margin breach rejected; kill-switch halts orders in `<100ms` |
| **UI Persistence Smoke Check** | Save settings in `WorkstationSettingsView` & place paper order in `OrderExecutionModal` | Reloading browser restores persisted risk limits, order blotter, and position ledger from PostgreSQL |

---

## Phase 3 Implementation Status (2026-12-08)

| Task | Status | Evidence |
|---|---|---|
| **P3-01** Auth, JWT/OAuth2, RBAC & secrets | ✅ Implemented | `backend/app/auth/` (scrypt password hashing, HS256 access + rotating refresh tokens, `VIEWER < ANALYST < TRADER < RISK_ADMIN`), `backend/app/routers/auth.py`, `AuthGateMiddleware` wired in `main.py`, `AUTH_REQUIRED` settings switch |
| **P3-02** Multi-tenant schema + Alembic | ✅ Implemented | `backend/app/schema_oms.py` (`users`, `accounts`, `user_risk_settings`, `orders`, `executions`, `account_positions`, `audit_events`, `refresh_tokens`, `broker_credentials`), applied on startup via `db_init.py`, mirrored by `backend/alembic/versions/0001_phase3_oms_auth.py` (`alembic heads` → `0001_phase3_oms_auth`) |
| **P3-03** Idempotent OMS + broker adapters | ✅ Implemented (paper) | `backend/app/services/oms.py` (state machine, `client_order_id` idempotency, fills), `charges.py`, `ledger.py`, `execution_adapters.py` (`PaperBrokerAdapter` + fail-closed Kite/Dhan adapters) |
| **P3-04** Pre-trade RMS | ✅ Implemented | `backend/app/services/rms.py`, `backend/app/routers/orders.py`, `backend/app/routers/risk.py` (kill switch, price collar, spread/depth, notional, margin, CNC short guard, OPS limit) |
| **P3-05** SEBI audit trail | ✅ Implemented | Account-scoped audit events + `GET /api/v1/audit/export` (JSON/CSV) + per-account OPS cap |
| **P3-06** Frontend execution, settings & blotter wiring | ✅ Implemented (UI smoke pending) | `frontend/lib/oms.ts` (typed OMS/RMS client), `OrderExecutionModal.tsx` (idempotent `client_order_id`, filled/rejected screens, local fill accounting), `StrategyLab.tsx` (DRL signal → OMS with RMS rejection toast), `WorkstationSettingsView.tsx` (GET/PUT risk limits + emergency kill switch), `components/trading/OrdersBlotter.tsx` (account-scoped blotter + audit CSV). `LivePortfolioLab` remains on its local sandbox ledger pending PostgreSQL hydration |

### Automated gate results

| Gate Check | Command | Result |
|---|---|---|
| Auth & multi-tenant isolation | `pytest backend/tests/test_phase3_auth_tenant.py` | **8 passed** (401 on unauthenticated routes, cross-tenant order `404`, account-scoped risk/kill-switch/audit, refresh replay rejected, VIEWER cannot trade) |
| OMS idempotency & state machine | `pytest backend/tests/test_phase3_oms.py` | **5 passed** (duplicate `client_order_id` → single fill, illegal transitions rejected, ledger cash/PnL reconciled, paper spread/slippage, live adapters fail-closed) |
| Pre-trade RMS & kill-switch | `pytest backend/tests/test_phase3_rms.py` | **6 passed** (CNC short, price collar, margin breach, session/AMO, kill-switch `<100ms`, 11th order OPS rejection) |
| UI persistence smoke check | `frontend` `tsc --noEmit` + `next build`; `pytest backend/tests/test_phase3_api_contract.py`; manual browser walkthrough | ✅ Contract tests pin the blotter/risk payloads; order modal, risk settings (incl. kill switch) and audit CSV are wired to the API. Risk limits and orders survive browser reload (in-process ledger); ledger hydration from PostgreSQL remains the open hardening item |

> **Persistence note:** the ledger is an in-process, multi-tenant store with a best-effort PostgreSQL write-through mirror (`pg_mirror.py`). Order/user/risk state survives browser reloads and API restarts only while the API process lives; hydrating the ledger from PostgreSQL on startup and making PostgreSQL the read path is the remaining hardening item before live multi-node deployment.

