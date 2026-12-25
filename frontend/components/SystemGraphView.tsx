"use client";

import React, { useMemo, useState } from "react";
import { Activity, GitFork, RefreshCw, Search, Server } from "lucide-react";
import { getApiBaseUrl } from "../lib/api";

interface GraphNode {
  id: string;
  label: string;
  sub: string;
  x: number;
  y: number;
  w: number;
  h: number;
  color: string;
  desc: string;
  modules: string[];
}

interface GraphEdge {
  id: string;
  from: string;
  to: string;
  label: string;
  proto: string;
  color: string;
  flows: string[];
  curve?: number;
}

interface EndpointDef {
  m: "GET" | "POST" | "PUT" | "DELETE" | "WEBSOCKET";
  p: string;
  r: string;
  c: string;
  d: string;
  a: string;
}

const NODES: GraphNode[] = [
  {
    id: "frontend",
    label: "Next.js 16 UI",
    sub: ":3000 • Zustand + Charts",
    x: 40, y: 185, w: 170, h: 78,
    color: "#38bdf8",
    desc: "14 workstation views (F&O Desk, Equity Terminal, Strategy Lab, Option Chain, GNN Risk Map, Orders Blotter, Settings) synced via Zustand + JWT AuthGate.",
    modules: ["AppShell.tsx", "usePortfolioStore.ts", "TradingTerminal.tsx", "EquityTerminalView.tsx", "StrategyLab.tsx", "OrdersBlotter.tsx"],
  },
  {
    id: "gateway",
    label: "FastAPI Gateway",
    sub: ":8000 • 8 Routers + MW",
    x: 325, y: 175, w: 195, h: 98,
    color: "#42A77A",
    desc: "Async API Gateway with AuthGateMiddleware (JWT + RBAC), MetricsMiddleware, CORSMiddleware, /ws/live-feed, and 71 REST/WS routes.",
    modules: ["main.py", "auth.py", "orders.py", "risk.py", "portfolio.py", "fno.py", "nse_market.py", "strategy.py", "websocket.py"],
  },
  {
    id: "ml_worker",
    label: "ML Worker",
    sub: ":8100 • PyTorch + GAT + ONNX",
    x: 660, y: 40, w: 190, h: 82,
    color: "#a855f7",
    desc: "Dedicated inference worker serving CausalTFTLiteV2, Heterogeneous Ensemble, CQR cones, PPO-GAE DRL, CausalGraphXGAT, and FinBERT INT8 ONNX.",
    modules: ["worker.py", "deep_forecaster.py", "ensemble_forecaster.py", "drl_policy.py", "gnn_engine.py", "portfolio_optimizer.py"],
  },
  {
    id: "redis",
    label: "Redis Pub/Sub",
    sub: ":6379 • Ticks + KillSwitch",
    x: 660, y: 185, w: 190, h: 78,
    color: "#f59e0b",
    desc: "Sub-millisecond tick bus (market:ticks:nse), nse:latest_prices hash, 10 OPS sliding window, and cross-worker risk:halted:{account_id} kill-switch latch.",
    modules: ["market:ticks:nse", "nse:latest_prices", "market:live:{sym}", "risk:halted:{acct}"],
  },
  {
    id: "postgres",
    label: "PostgreSQL / TSDB",
    sub: ":5432/5433 • OMS + Bars",
    x: 660, y: 325, w: 190, h: 82,
    color: "#159570",
    desc: "Durable store for users, accounts, orders, executions, audit_events, historical_stock_data, intraday_bars hypertable, universe_membership, shadow_parity_daily.",
    modules: ["schema_oms.py", "pg_oms_store.py", "pg_auth.py", "0004_pit_and_shadow_parity.py", "0005_intraday_bars.py"],
  },
  {
    id: "feed_worker",
    label: "Feed & Schedulers",
    sub: "IST 09:15–15:30 + Bars",
    x: 325, y: 355, w: 195, h: 78,
    color: "#06b6d4",
    desc: "feed_worker.py, bar_builder.py (1m/5m/15m/1h/1D), instrument_master.py, scheduler_worker.py (MIS squareoff, drift, shadow), news_scheduler.py.",
    modules: ["feed_worker.py", "bar_builder.py", "instrument_master.py", "broker_adapters.py", "scheduler_worker.py", "shadow_runner.py"],
  },
  {
    id: "external",
    label: "Brokers & Exchanges",
    sub: "Kite / Dhan / YF / NSE",
    x: 40, y: 355, w: 170, h: 78,
    color: "#C8A96B",
    desc: "External feeds: Zerodha Kite & DhanHQ binary WebSockets, Yahoo Finance OHLCV/live stream, NSE Bhavcopy archives, and SEBI RSS.",
    modules: ["KiteBinaryDecoder", "DhanBinaryDecoder", "yahoo_feed.py", "nse_calendar.py", "sebi_policy_tracker.py"],
  },
  {
    id: "ops",
    label: "Observability & MLOps",
    sub: "Prom / Grafana / MLflow",
    x: 325, y: 30, w: 195, h: 74,
    color: "#ec4899",
    desc: "Prometheus /metrics scraping, Grafana dashboards, MLflow (:5000) experiment tracking, drift_monitor.py (PSI), and eval_oos Promotion Gate v2.",
    modules: ["observability.py", "prometheus.yml", "drift_monitor.py", "eval_oos.py", "shadow_retrain.py"],
  },
];

const EDGES: GraphEdge[] = [
  { id: "e1", from: "frontend", to: "gateway", label: "REST JSON + JWT (/api/v1/*)", proto: "HTTP", color: "#38bdf8", flows: ["all", "orders", "ml", "auth", "shadow"] },
  { id: "e2", from: "frontend", to: "gateway", label: "WebSocket (/ws/live-feed)", proto: "WS", color: "#06b6d4", flows: ["all", "feed", "auth"], curve: 26 },
  { id: "e3", from: "gateway", to: "ml_worker", label: "Async HTTP RPC (ML_WORKER_URL)", proto: "RPC", color: "#a855f7", flows: ["all", "ml"] },
  { id: "e4", from: "gateway", to: "redis", label: "Pub/Sub Consume + KillSwitch Latch", proto: "REDIS", color: "#f59e0b", flows: ["all", "feed", "orders"] },
  { id: "e5", from: "gateway", to: "postgres", label: "asyncpg Pool (OMS, Auth, History)", proto: "SQL", color: "#159570", flows: ["all", "orders", "auth", "shadow"] },
  { id: "e6", from: "external", to: "feed_worker", label: "Binary WS / YF / NSE Bhavcopy / RSS", proto: "STREAM", color: "#C8A96B", flows: ["all", "feed"] },
  { id: "e7", from: "feed_worker", to: "redis", label: "Publish Ticks & Forming Bars", proto: "REDIS", color: "#f59e0b", flows: ["all", "feed"] },
  { id: "e8", from: "feed_worker", to: "postgres", label: "Persist intraday_bars & Shadow Parity", proto: "SQL", color: "#159570", flows: ["all", "feed", "shadow"] },
  { id: "e9", from: "gateway", to: "external", label: "On-Demand YF / Fail-Closed Broker Adapter", proto: "HTTP", color: "#38bdf8", flows: ["all", "orders", "feed"] },
  { id: "e10", from: "ml_worker", to: "postgres", label: "Load Historical OHLCV & PIT Universe", proto: "SQL", color: "#159570", flows: ["all", "ml", "shadow"] },
  { id: "e11", from: "ml_worker", to: "redis", label: "Read Live 18/56-Alpha Buffers", proto: "REDIS", color: "#f59e0b", flows: ["all", "ml"] },
  { id: "e12", from: "gateway", to: "ops", label: "Expose /metrics & Structlog JSON", proto: "METRICS", color: "#ec4899", flows: ["all", "orders", "ml"] },
  { id: "e13", from: "ml_worker", to: "ops", label: "MLflow Runs, PSI Drift & /metrics", proto: "METRICS", color: "#ec4899", flows: ["all", "ml"] },
  { id: "e14", from: "feed_worker", to: "gateway", label: "NewsScheduler & Shadow EOD Triggers", proto: "INTERNAL", color: "#06b6d4", flows: ["all", "shadow", "feed"], curve: -24 },
];

const FLOWS = [
  { id: "all", label: "All Connections (14)" },
  { id: "feed", label: "Live Feed (09:15–15:30)" },
  { id: "orders", label: "Orders, RMS & KillSwitch" },
  { id: "ml", label: "ML Forecast & GNN" },
  { id: "auth", label: "JWT Auth & WS Tickets" },
  { id: "shadow", label: "20d Shadow Parity & PIT" },
];

const ENDPOINTS: EndpointDef[] = [
  { m: "GET", p: "/health", r: "system", c: "PostgreSQL (SELECT 1) + Redis (PING)", d: "Readiness probe returning HEALTHY/DEGRADED", a: "Public" },
  { m: "GET", p: "/health/ready", r: "system", c: "PostgreSQL + Redis", d: "Kubernetes/Docker readiness alias", a: "Public" },
  { m: "GET", p: "/health/live", r: "system", c: "FastAPI process", d: "Liveness check", a: "Public" },
  { m: "GET", p: "/metrics", r: "system", c: "MetricsMiddleware -> Prometheus", d: "Prometheus exposition format metrics", a: "Public" },
  { m: "GET", p: "/api/v1/market/tickers", r: "system", c: "Alias -> /api/v1/nse/tickers", d: "Compatibility market ticker feed", a: "AuthGate" },
  { m: "POST", p: "/api/v1/auth/register", r: "auth", c: "TradingLedger + PostgreSQL (users, accounts)", d: "Register user with scrypt password hash & JWT", a: "Public" },
  { m: "POST", p: "/api/v1/auth/login", r: "auth", c: "TradingLedger + PostgreSQL (users, refresh_tokens)", d: "Issue HS256 access + rotating refresh token", a: "Public" },
  { m: "POST", p: "/api/v1/auth/refresh", r: "auth", c: "PostgreSQL (refresh_tokens)", d: "Rotate refresh token (jti uniqueness)", a: "Public" },
  { m: "POST", p: "/api/v1/auth/ws-ticket", r: "auth", c: "Short-lived authenticated WS ticket", d: "Mint authenticated WebSocket ticket", a: "Principal" },
  { m: "PUT", p: "/api/v1/auth/broker-credentials", r: "auth", c: "PostgreSQL (broker_credentials, encrypted)", d: "Store encrypted Kite/Dhan broker keys", a: "TRADER+" },
  { m: "GET", p: "/api/v1/auth/broker-credentials", r: "auth", c: "PostgreSQL (broker_credentials)", d: "Check masked broker credential status", a: "TRADER+" },
  { m: "POST", p: "/api/v1/orders", r: "orders", c: "OrderService -> RMS -> KillSwitch (Redis) -> PaperBrokerAdapter -> PostgreSQL", d: "Idempotent order placement & lifecycle transition", a: "TRADER+" },
  { m: "GET", p: "/api/v1/orders", r: "orders", c: "PgOmsStore / TradingLedger (orders)", d: "Account-scoped order blotter list", a: "Principal" },
  { m: "GET", p: "/api/v1/orders/{order_id}", r: "orders", c: "PgOmsStore / TradingLedger (orders)", d: "Account-scoped single order lookup", a: "Principal" },
  { m: "GET", p: "/api/v1/risk/settings", r: "risk", c: "TradingLedger + PostgreSQL (user_risk_settings)", d: "Fetch VaR, drawdown & notional risk limits", a: "Principal" },
  { m: "PUT", p: "/api/v1/risk/settings", r: "risk", c: "TradingLedger + PostgreSQL (user_risk_settings, audit_events)", d: "Update account risk limits & GNN sensitivity", a: "TRADER+" },
  { m: "POST", p: "/api/v1/risk/kill-switch", r: "risk", c: "Redis (risk:halted:{acct}) + OrderService.cancel_open_orders", d: "Trip emergency kill switch & cancel open orders", a: "TRADER+" },
  { m: "GET", p: "/api/v1/audit/export", r: "risk", c: "PostgreSQL / TradingLedger (audit_events)", d: "Export SEBI-compliant JSON/CSV audit trail", a: "TRADER+" },
  { m: "GET", p: "/api/v1/portfolio/summary", r: "portfolio", c: "portfolio_risk.py (VaR/CVaR/Cornish-Fisher) + DB", d: "Portfolio equity, exposure & risk metrics", a: "AuthGate" },
  { m: "GET", p: "/api/v1/portfolio/positions", r: "portfolio", c: "PostgreSQL / TradingLedger (account_positions)", d: "List active equity/F&O positions", a: "AuthGate" },
  { m: "POST", p: "/api/v1/portfolio/sync-positions", r: "portfolio", c: "PostgreSQL / TradingLedger", d: "Bulk sync positions", a: "AuthGate" },
  { m: "DELETE", p: "/api/v1/portfolio/positions/{symbol}", r: "portfolio", c: "PostgreSQL / TradingLedger", d: "Remove position by symbol", a: "AuthGate" },
  { m: "POST", p: "/api/v1/portfolio/positions/clear", r: "portfolio", c: "PostgreSQL / TradingLedger", d: "Clear portfolio positions", a: "AuthGate" },
  { m: "GET", p: "/api/v1/portfolio/lab-positions", r: "portfolio", c: "LivePortfolioLab JSON/DB book", d: "Fetch paper portfolio lab holdings", a: "AuthGate" },
  { m: "POST", p: "/api/v1/portfolio/lab-positions", r: "portfolio", c: "LivePortfolioLab + Yahoo quotes", d: "Add/update paper lab position", a: "AuthGate" },
  { m: "DELETE", p: "/api/v1/portfolio/lab-positions/{symbol}", r: "portfolio", c: "LivePortfolioLab store", d: "Delete paper lab position", a: "AuthGate" },
  { m: "POST", p: "/api/v1/portfolio/lab-positions/clear", r: "portfolio", c: "LivePortfolioLab store", d: "Reset paper lab positions", a: "AuthGate" },
  { m: "GET", p: "/api/v1/portfolio/risk/gnn-metrics", r: "portfolio", c: "daily_gnn_service -> ML Worker (/v1/gnn/evaluate) / CausalGraphXGAT", d: "Daily systemic GNN risk index & contagion matrix", a: "AuthGate" },
  { m: "POST", p: "/api/v1/portfolio/risk/gnn-simulate", r: "portfolio", c: "ML Worker (/v1/gnn/shock) / gnn_engine.py", d: "Propagate shock across CausalGraphXGAT network", a: "AuthGate" },
  { m: "POST", p: "/api/v1/portfolio/risk/recalculate-daily-gnn", r: "portfolio", c: "daily_gnn_service + PostgreSQL (60d returns)", d: "Recompute daily 40-stock GNN contagion payload", a: "AuthGate" },
  { m: "POST", p: "/api/v1/portfolio/customer/login", r: "portfolio", c: "customer_portfolio_db.py (JSON)", d: "Customer profile login (sha256 ID)", a: "AuthGate" },
  { m: "POST", p: "/api/v1/portfolio/customer/register", r: "portfolio", c: "customer_portfolio_db.py", d: "Create customer demo/paper profile", a: "AuthGate" },
  { m: "GET", p: "/api/v1/portfolio/customer/profiles", r: "portfolio", c: "customer_portfolio_db.py", d: "List saved customer profiles", a: "AuthGate" },
  { m: "GET", p: "/api/v1/portfolio/customer/{customer_id}/live", r: "portfolio", c: "customer_portfolio_db + Yahoo batch quotes", d: "Customer live MTM portfolio valuation", a: "CustomerAuth" },
  { m: "POST", p: "/api/v1/portfolio/customer/{customer_id}/sync-positions", r: "portfolio", c: "customer_portfolio_db.py", d: "Sync customer positions", a: "CustomerAuth" },
  { m: "DELETE", p: "/api/v1/portfolio/customer/{customer_id}/positions/{symbol}", r: "portfolio", c: "customer_portfolio_db.py", d: "Delete customer position", a: "CustomerAuth" },
  { m: "POST", p: "/api/v1/portfolio/customer/{customer_id}/clear", r: "portfolio", c: "customer_portfolio_db.py", d: "Clear customer positions", a: "CustomerAuth" },
  { m: "POST", p: "/api/v1/portfolio/yfinance-batch-quotes", r: "portfolio", c: "Yahoo Finance (asyncio.to_thread)", d: "Batch real-time YF equity quotes", a: "AuthGate" },
  { m: "GET", p: "/api/v1/portfolio/yfinance-quote/{symbol}", r: "portfolio", c: "Yahoo Finance (asyncio.to_thread)", d: "Single symbol live YF quote", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/expiries/{symbol}", r: "fno", c: "nse_calendar.py (XNSE)", d: "Upcoming weekly/monthly F&O expiry dates", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/chain/{symbol}", r: "fno", c: "options_math.py (BSM/Brent IV/GEX/MaxPain) + Redis/WS", d: "Live strike matrix with Greeks, PCR & Max Pain", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/option-chain/{symbol}", r: "fno", c: "Alias -> /api/v1/fno/chain/{symbol}", d: "Option chain compatibility alias", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/history/{symbol}", r: "fno", c: "Yahoo Finance + ai_audit_service CSV cache + WS live state", d: "Multi-timeframe OHLCV candles (1m..1D)", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/detect-patterns/{symbol}", r: "fno", c: "ml_service/pattern_detector.py", d: "Algorithmic double top/bottom, H&S, flag detection", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/sebi-policies", r: "fno", c: "ml_service/sebi_policy_tracker.py", d: "ASM/GSM surveillance & circuit band policy feed", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/ai-scan/sync-status", r: "fno", c: "news_scheduler.py", d: "News & FinBERT synchronization status", a: "AuthGate" },
  { m: "POST", p: "/api/v1/fno/ai-scan/sync-news", r: "fno", c: "news_scheduler.py + FinBERT ONNX", d: "Trigger manual RSS + SEBI news sentiment cycle", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/ai-universe-audit", r: "fno", c: "ai_audit_service.py + CausalTFTLite + DRL", d: "Multi-factor audit across NSE/BSE universe", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/stock-audit/{symbol}", r: "fno", c: "ai_audit_service.py", d: "Single-stock technical & quant factor audit", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/ai-scan/{symbol}", r: "fno", c: "deep_forecaster.py + FinBERT + pattern_detector", d: "Composite AI scan score & signal", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/depth/{symbol}", r: "fno", c: "Redis / broker L2 depth (503 in strict mode)", d: "5-level bids/asks market depth", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/market-depth/{symbol}", r: "fno", c: "Alias -> /api/v1/fno/depth/{symbol}", d: "Market depth compatibility alias", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/gnn-signals", r: "fno", c: "daily_gnn_service + gnn_engine", d: "Active GNN contagion signals for F&O desk", a: "AuthGate" },
  { m: "GET", p: "/api/v1/fno/goal-prediction/{symbol}", r: "fno", c: "deep_forecaster.py + CQR quantiles", d: "Goal-matcher horizon probability & target envelope", a: "AuthGate" },
  { m: "GET", p: "/api/v1/nse/market-status", r: "nse_market", c: "nse_calendar.py (IST phases & holidays)", d: "Live exchange phase (PRE_OPEN/CONTINUOUS/CLOSED)", a: "AuthGate" },
  { m: "GET", p: "/api/v1/nse/tickers", r: "nse_market", c: "Redis (nse:latest_prices) + WS state + strict 503 guard", d: "All NSE/BSE live & cached market tickers", a: "AuthGate" },
  { m: "GET", p: "/api/v1/nse/search", r: "nse_market", c: "PostgreSQL / Securities Master", d: "Symbol & company autocomplete search", a: "AuthGate" },
  { m: "GET", p: "/api/v1/nse/securities", r: "nse_market", c: "PostgreSQL (securities_master)", d: "Full NSE & BSE securities catalog", a: "AuthGate" },
  { m: "GET", p: "/api/v1/nse/history/{symbol}", r: "nse_market", c: "PostgreSQL (historical_stock_data) + YahooDirectDB", d: "1Y–5Y historical daily OHLCV candles", a: "AuthGate" },
  { m: "GET", p: "/api/v1/nse/sectors", r: "nse_market", c: "sector_map.json / securities_master", d: "Sector breakdown & counts", a: "AuthGate" },
  { m: "GET", p: "/api/v1/nse/db-stats", r: "nse_market", c: "PostgreSQL / SQLite", d: "Stored bars & symbol coverage stats", a: "AuthGate" },
  { m: "POST", p: "/api/v1/nse/sync-single/{symbol}", r: "nse_market", c: "YahooDirectDBEngine -> PostgreSQL", d: "Sync one symbol's OHLCV history into DB", a: "AuthGate" },
  { m: "POST", p: "/api/v1/nse/sync-yahoo-db", r: "nse_market", c: "YahooDirectDBEngine -> PostgreSQL", d: "Batch sync tracked equities into DB", a: "AuthGate" },
  { m: "POST", p: "/api/v1/nse/sync-master", r: "nse_market", c: "NSE EQUITY_L.csv -> PostgreSQL", d: "Refresh NSE/BSE securities master", a: "AuthGate" },
  { m: "GET", p: "/api/v1/strategy/drl-agent/{symbol}", r: "strategy", c: "ML Worker (/v1/strategy/drl-signal) / drl_policy.py", d: "PPO-GAE action (LONG/SHORT/HOLD/HEDGE) & Kelly size", a: "AuthGate" },
  { m: "POST", p: "/api/v1/strategy/drl-backtest", r: "strategy", c: "ML Worker (/v1/strategy/drl-backtest) / DRLExecutionSimulator", d: "Cost-aware DRL equity curve & Sortino/Sharpe", a: "AuthGate" },
  { m: "GET", p: "/api/v1/strategy/deep-forecast/{symbol}", r: "strategy", c: "ML Worker (/v1/strategy/deep-forecast) / CausalTFTLite + CQR", d: "Fixed 20-day forecast with 80%/95% CQR cones", a: "AuthGate" },
  { m: "WEBSOCKET", p: "/ws", r: "websocket", c: "Redis Pub/Sub (market:ticks:nse) + 100ms conflation", d: "Primary WebSocket alias", a: "WS Ticket" },
  { m: "WEBSOCKET", p: "/ws/live-feed", r: "websocket", c: "Redis Pub/Sub (market:ticks:nse) + 100ms conflation", d: "Live equity, F&O & bar stream to UI charts", a: "WS Ticket" },
  { m: "WEBSOCKET", p: "/api/v1/ws", r: "websocket", c: "Redis Pub/Sub (market:ticks:nse)", d: "Versioned WebSocket alias", a: "WS Ticket" },
  { m: "WEBSOCKET", p: "/api/v1/ws/live-feed", r: "websocket", c: "Redis Pub/Sub (market:ticks:nse)", d: "Versioned live-feed WebSocket alias", a: "WS Ticket" },
  { m: "GET", p: "/health/live", r: "ml_worker", c: "ML Worker (:8100)", d: "ML worker liveness probe", a: "Internal" },
  { m: "GET", p: "/health/ready", r: "ml_worker", c: "Checkpoints verification", d: "Checks required .pt/.onnx model files", a: "Internal" },
  { m: "GET", p: "/v1/models", r: "ml_worker", c: "Model metadata JSONs", d: "Lists loaded model versions & SHA256", a: "Internal" },
  { m: "POST", p: "/v1/infer", r: "ml_worker", c: "ONNX Runtime session (fail-closed if unexported)", d: "Low-latency ONNX tensor inference", a: "Internal" },
  { m: "POST", p: "/v1/strategy/drl-signal", r: "ml_worker", c: "drl_policy.py + ensemble_forecaster.py", d: "RPC handler for DRL agent signal", a: "Internal" },
  { m: "POST", p: "/v1/strategy/drl-backtest", r: "ml_worker", c: "DRLExecutionSimulator", d: "RPC handler for DRL backtest simulation", a: "Internal" },
  { m: "POST", p: "/v1/strategy/deep-forecast", r: "ml_worker", c: "CausalTFTLiteV2 + ConformalCalibrator", d: "RPC handler for 20-day quantile forecast", a: "Internal" },
  { m: "POST", p: "/v1/gnn/evaluate", r: "ml_worker", c: "CausalGraphXGAT + graph_builder.py", d: "RPC handler for systemic GNN contagion graph", a: "Internal" },
  { m: "POST", p: "/v1/gnn/shock", r: "ml_worker", c: "CausalGraphXGAT shock propagator", d: "RPC handler for shock scenario propagation", a: "Internal" },
  { m: "GET", p: "/metrics", r: "ml_worker", c: "Prometheus counter/latency metrics", d: "ML worker Prometheus telemetry", a: "Internal" },
];

export const SystemGraphView: React.FC = () => {
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [activeFlow, setActiveFlow] = useState<string>("all");
  const [search, setSearch] = useState<string>("");
  const [routerFilter, setRouterFilter] = useState<string>("ALL");
  const [methodFilter, setMethodFilter] = useState<string>("ALL");
  const [healthStatus, setHealthStatus] = useState<string | null>(null);
  const [probing, setProbing] = useState<boolean>(false);

  const nodeMap = useMemo(() => Object.fromEntries(NODES.map((n) => [n.id, n])), []);
  const routers = useMemo(() => Array.from(new Set(ENDPOINTS.map((e) => e.r))), []);

  const filteredEndpoints = useMemo(() => {
    const q = search.trim().toLowerCase();
    return ENDPOINTS.filter((ep) => {
      if (routerFilter !== "ALL" && ep.r !== routerFilter) return false;
      if (methodFilter !== "ALL" && ep.m !== methodFilter) return false;
      if (selectedNode === "ml_worker" && ep.r !== "ml_worker" && !ep.c.toLowerCase().includes("ml worker")) return false;
      if (selectedNode === "redis" && !ep.c.toLowerCase().includes("redis")) return false;
      if (selectedNode === "postgres" && !ep.c.toLowerCase().includes("postgres") && !ep.c.toLowerCase().includes("db")) return false;
      if (q && !(ep.p + " " + ep.r + " " + ep.c + " " + ep.d).toLowerCase().includes(q)) return false;
      return true;
    });
  }, [search, routerFilter, methodFilter, selectedNode]);

  const probeLive = async () => {
    setProbing(true);
    try {
      const res = await fetch(`${getApiBaseUrl()}/health`);
      if (res.ok) {
        const data = await res.json();
        setHealthStatus(`${data.status} (PG:${data.postgres_connected ? "OK" : "DOWN"}, Redis:${data.redis_connected ? "OK" : "DOWN"})`);
      } else {
        setHealthStatus(`HTTP ${res.status}`);
      }
    } catch {
      setHealthStatus("Backend offline (:8000)");
    } finally {
      setProbing(false);
    }
  };

  const activeNodeObj = selectedNode ? nodeMap[selectedNode] : null;
  const activeEdgeObj = selectedEdge ? EDGES.find((e) => e.id === selectedEdge) : null;

  return (
    <div className="space-y-4 font-sans text-[#F2F0E8]">
      {/* Header */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="text-[10px] font-mono text-[#159570] uppercase tracking-wider font-semibold flex items-center gap-1.5">
            <GitFork className="h-3.5 w-3.5" />
            <span>QUANTCOPILOT SYSTEM TOPOLOGY &amp; API GRAPH</span>
          </div>
          <h2 className="text-lg font-bold text-[#F2F0E8] mt-0.5">
            All 81 Endpoints, Data Flows &amp; Service Connections
          </h2>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs font-mono">
          <span className="px-2.5 py-1 rounded-sm bg-[#0C100F] border border-white/[0.08] text-[#A7ADA8]">
            8 Services &bull; 14 Links &bull; {ENDPOINTS.length} Endpoints
          </span>
          <button
            onClick={probeLive}
            disabled={probing}
            className="flex items-center gap-1.5 px-3 py-1 rounded-sm bg-[#159570] hover:bg-[#0E6B50] text-[#F2F0E8] font-semibold transition-colors"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${probing ? "animate-spin" : ""}`} />
            <span>Probe /health</span>
          </button>
          {healthStatus && (
            <span className="px-2.5 py-1 rounded-sm bg-[#161C19] border border-[#159570]/40 text-[#42A77A]">
              {healthStatus}
            </span>
          )}
        </div>
      </div>

      {/* Flow Tracer Strip */}
      <div className="flex flex-wrap items-center gap-1.5 text-xs">
        <span className="text-[#68716C] font-mono mr-1">TRACE FLOW:</span>
        {FLOWS.map((f) => (
          <button
            key={f.id}
            onClick={() => {
              setActiveFlow(f.id);
              setSelectedNode(null);
              setSelectedEdge(null);
            }}
            className={`px-2.5 py-1 rounded-sm border font-mono text-[11px] transition-colors ${
              activeFlow === f.id
                ? "bg-[#159570]/20 text-[#42A77A] border-[#159570]/50 font-semibold"
                : "bg-[#111614] text-[#A7ADA8] border-white/[0.065] hover:text-[#F2F0E8]"
            }`}
          >
            {f.label}
          </button>
        ))}
        {(selectedNode || selectedEdge || activeFlow !== "all") && (
          <button
            onClick={() => {
              setSelectedNode(null);
              setSelectedEdge(null);
              setActiveFlow("all");
            }}
            className="ml-auto px-2.5 py-1 rounded-sm bg-[#0C100F] border border-white/[0.08] text-[#A7ADA8] hover:text-[#F2F0E8] font-mono text-[11px]"
          >
            Reset
          </button>
        )}
      </div>

      {/* Interactive SVG Topology + Connection Inspector */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-8 bg-[#111614] border border-white/[0.065] rounded-sm p-3 overflow-x-auto">
          <svg viewBox="0 0 980 480" className="w-full min-w-[680px] h-auto select-none">
            <defs>
              <marker id="sys-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="currentColor" />
              </marker>
            </defs>
            {EDGES.map((edge) => {
              const src = nodeMap[edge.from];
              const dst = nodeMap[edge.to];
              const x1 = src.x + src.w / 2;
              const y1 = src.y + src.h / 2;
              const x2 = dst.x + dst.w / 2;
              const y2 = dst.y + dst.h / 2;
              const mx = (x1 + x2) / 2;
              const my = (y1 + y2) / 2 + (edge.curve || 0);
              const inFlow = edge.flows.includes(activeFlow);
              const touches = !selectedNode || edge.from === selectedNode || edge.to === selectedNode;
              const highlighted = inFlow && touches && (!selectedEdge || selectedEdge === edge.id);
              const d = edge.curve ? `M ${x1} ${y1} Q ${mx} ${my} ${x2} ${y2}` : `M ${x1} ${y1} L ${x2} ${y2}`;

              return (
                <g
                  key={edge.id}
                  onClick={() => {
                    setSelectedEdge(edge.id);
                    setSelectedNode(null);
                  }}
                  style={{ cursor: "pointer", opacity: highlighted ? 1 : 0.16, color: edge.color }}
                >
                  <path
                    d={d}
                    fill="none"
                    stroke={edge.color}
                    strokeWidth={selectedEdge === edge.id ? 3.5 : highlighted ? 2.2 : 1.4}
                    strokeDasharray={activeFlow !== "all" && highlighted ? "6 4" : undefined}
                    markerEnd="url(#sys-arrow)"
                  />
                  {highlighted && (
                    <text x={mx} y={my - (edge.curve ? 4 : 6)} textAnchor="middle" fontSize="11" fill="#A7ADA8" className="font-mono">
                      {edge.proto}
                    </text>
                  )}
                </g>
              );
            })}

            {NODES.map((node) => {
              const isSelected = selectedNode === node.id;
              const connected = selectedNode
                ? EDGES.some((e) => (e.from === selectedNode && e.to === node.id) || (e.to === selectedNode && e.from === node.id))
                : true;
              const inFlow = activeFlow === "all" || EDGES.some((e) => e.flows.includes(activeFlow) && (e.from === node.id || e.to === node.id));
              const active = (isSelected || connected) && inFlow;

              return (
                <g
                  key={node.id}
                  onClick={() => {
                    setSelectedNode(node.id);
                    setSelectedEdge(null);
                  }}
                  style={{ cursor: "pointer", opacity: active ? 1 : 0.25 }}
                >
                  <rect
                    x={node.x}
                    y={node.y}
                    width={node.w}
                    height={node.h}
                    rx={6}
                    fill="#0C100F"
                    stroke={isSelected ? "#42A77A" : node.color}
                    strokeWidth={isSelected ? 2.8 : 1.6}
                  />
                  <text x={node.x + node.w / 2} y={node.y + 32} textAnchor="middle" fontSize="13" fontWeight="700" fill="#F2F0E8">
                    {node.label}
                  </text>
                  <text x={node.x + node.w / 2} y={node.y + 52} textAnchor="middle" fontSize="11" fill="#A7ADA8" className="font-mono">
                    {node.sub}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        {/* Inspector Panel */}
        <div className="lg:col-span-4 bg-[#111614] border border-white/[0.065] rounded-sm p-3.5 space-y-3 text-xs">
          <div className="flex items-center justify-between border-b border-white/[0.065] pb-2">
            <span className="font-mono uppercase text-[11px] text-[#A7ADA8] flex items-center gap-1.5">
              <Server className="h-3.5 w-3.5 text-[#159570]" />
              <span>Connection Inspector</span>
            </span>
            <span className="px-2 py-0.5 rounded-sm bg-[#161C19] border border-white/[0.08] font-mono text-[10px] text-[#42A77A]">
              {activeNodeObj ? activeNodeObj.id.toUpperCase() : activeEdgeObj ? activeEdgeObj.proto : "OVERVIEW"}
            </span>
          </div>

          {activeEdgeObj ? (
            <div className="space-y-2.5">
              <div className="p-2.5 rounded-sm bg-[#0C100F] border border-white/[0.065]">
                <div className="font-bold text-[#F2F0E8] font-mono">
                  {activeEdgeObj.from.toUpperCase()} &rarr; {activeEdgeObj.to.toUpperCase()}
                </div>
                <div className="text-[#42A77A] font-mono mt-1">{activeEdgeObj.label}</div>
              </div>
              <div>
                <div className="text-[#68716C] mb-1">Active in Flows:</div>
                <div className="flex flex-wrap gap-1">
                  {activeEdgeObj.flows.map((f) => (
                    <span key={f} className="px-2 py-0.5 rounded-sm bg-[#161C19] border border-white/[0.065] font-mono">
                      {f}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          ) : activeNodeObj ? (
            <div className="space-y-2.5 max-h-[380px] overflow-y-auto">
              <div className="p-2.5 rounded-sm bg-[#0C100F] border border-white/[0.065]">
                <div className="font-bold text-sm text-[#F2F0E8]">{activeNodeObj.label}</div>
                <div className="text-[#A7ADA8] mt-1">{activeNodeObj.desc}</div>
              </div>
              <div>
                <div className="text-[#68716C] mb-1">Modules / Stores:</div>
                <div className="flex flex-wrap gap-1">
                  {activeNodeObj.modules.map((m) => (
                    <span key={m} className="px-2 py-0.5 rounded-sm bg-[#0C100F] border border-white/[0.065] font-mono text-[11px]">
                      {m}
                    </span>
                  ))}
                </div>
              </div>
              <div>
                <div className="text-[#68716C] mb-1">Connections:</div>
                <div className="space-y-1.5">
                  {EDGES.filter((e) => e.from === activeNodeObj.id || e.to === activeNodeObj.id).map((e) => (
                    <div key={e.id} className="p-2 rounded-sm bg-[#0C100F] border border-white/[0.065]">
                      <div className="font-mono text-[#42A77A]">{e.from} &rarr; {e.to} [{e.proto}]</div>
                      <div className="text-[#A7ADA8]">{e.label}</div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            <div className="space-y-2 text-[#A7ADA8]">
              <p>Click any node or edge in the topology graph to inspect its endpoints, protocols, and databases.</p>
              <div className="p-2.5 rounded-sm bg-[#0C100F] border border-white/[0.065]">
                <b className="text-[#F2F0E8]">1. Live Feed Path:</b> Broker WS / Yahoo / Bhavcopy &rarr; <code>feed_worker.py</code> + <code>bar_builder.py</code> &rarr; Redis <code>market:ticks:nse</code> &amp; TimescaleDB <code>intraday_bars</code> &rarr; <code>/ws/live-feed</code>.
              </div>
              <div className="p-2.5 rounded-sm bg-[#0C100F] border border-white/[0.065]">
                <b className="text-[#F2F0E8]">2. Order &amp; RMS Path:</b> UI Ticket &rarr; <code>POST /api/v1/orders</code> &rarr; <code>OrderService</code> &rarr; RMS + Redis KillSwitch &rarr; <code>PaperBrokerAdapter</code> &rarr; PostgreSQL.
              </div>
              <div className="p-2.5 rounded-sm bg-[#0C100F] border border-white/[0.065]">
                <b className="text-[#F2F0E8]">3. AI &amp; GNN Path:</b> Gateway routes <code>/strategy/*</code> &amp; <code>/portfolio/risk/*</code> via RPC to ML Worker (:8100).
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Complete 81-Endpoint Directory */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-sm font-bold text-[#F2F0E8]">
            <Activity className="h-4 w-4 text-[#159570]" />
            <span>Complete Endpoint &amp; Channel Directory</span>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs font-mono">
            <div className="flex items-center gap-1.5 bg-[#0C100F] border border-white/[0.08] px-2.5 py-1 rounded-sm">
              <Search className="h-3.5 w-3.5 text-[#68716C]" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search endpoint, service..."
                className="bg-transparent text-[#F2F0E8] focus:outline-none w-48"
              />
            </div>
            <select
              value={routerFilter}
              onChange={(e) => setRouterFilter(e.target.value)}
              className="bg-[#0C100F] border border-white/[0.08] px-2 py-1 rounded-sm text-[#F2F0E8]"
            >
              <option value="ALL">All Routers</option>
              {routers.map((r) => (
                <option key={r} value={r}>{r}</option>
              ))}
            </select>
            <select
              value={methodFilter}
              onChange={(e) => setMethodFilter(e.target.value)}
              className="bg-[#0C100F] border border-white/[0.08] px-2 py-1 rounded-sm text-[#F2F0E8]"
            >
              <option value="ALL">All Methods</option>
              <option value="GET">GET</option>
              <option value="POST">POST</option>
              <option value="PUT">PUT</option>
              <option value="DELETE">DELETE</option>
              <option value="WEBSOCKET">WEBSOCKET</option>
            </select>
            <span className="text-[#A7ADA8]">{filteredEndpoints.length} / {ENDPOINTS.length}</span>
          </div>
        </div>

        <div className="overflow-x-auto max-h-[380px] border border-white/[0.065] rounded-sm">
          <table className="w-full text-left border-collapse text-xs">
            <thead className="bg-[#0C100F] text-[#A7ADA8] sticky top-0 border-b border-white/[0.065] font-mono">
              <tr>
                <th className="py-2 px-2.5">Method</th>
                <th className="py-2 px-2.5">Endpoint Path</th>
                <th className="py-2 px-2.5">Router</th>
                <th className="py-2 px-2.5">Connected To &amp; Purpose</th>
                <th className="py-2 px-2.5">Auth</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.04]">
              {filteredEndpoints.map((ep, idx) => (
                <tr key={`${ep.m}-${ep.p}-${idx}`} className="hover:bg-[#161C19]">
                  <td className="py-1.5 px-2.5 font-mono whitespace-nowrap">
                    <span
                      className={`px-1.5 py-0.5 rounded-sm text-[10px] font-semibold ${
                        ep.m === "GET"
                          ? "bg-[#159570]/20 text-[#42A77A]"
                          : ep.m === "POST"
                          ? "bg-[#38bdf8]/20 text-[#38bdf8]"
                          : ep.m === "PUT"
                          ? "bg-[#C8A96B]/20 text-[#C8A96B]"
                          : ep.m === "DELETE"
                          ? "bg-[#C45D62]/20 text-[#C45D62]"
                          : "bg-[#06b6d4]/20 text-[#06b6d4]"
                      }`}
                    >
                      {ep.m}
                    </span>
                  </td>
                  <td className="py-1.5 px-2.5 font-mono text-[#F2F0E8] whitespace-nowrap">{ep.p}</td>
                  <td className="py-1.5 px-2.5 font-mono text-[#A7ADA8] whitespace-nowrap">{ep.r}</td>
                  <td className="py-1.5 px-2.5">
                    <div className="text-[#F2F0E8]">{ep.c}</div>
                    <div className="text-[#68716C]">{ep.d}</div>
                  </td>
                  <td className="py-1.5 px-2.5 font-mono text-[#A7ADA8] whitespace-nowrap">{ep.a}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
