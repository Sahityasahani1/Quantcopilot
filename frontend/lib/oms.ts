/**
 * Typed client for the Phase 3 OMS / RMS / audit endpoints.
 * Auth headers are injected automatically by `lib/auth.ts` (`installAuthFetch`).
 */

import { getApiBaseUrl } from "./api";

export type OrderSide = "BUY" | "SELL";
export type OrderProduct = "INTRADAY" | "DELIVERY" | "OPTIONS_NRML";
export type OrderType = "MARKET" | "LIMIT";
export type OrderStatus =
  | "CREATED"
  | "VALIDATED"
  | "RISK_APPROVED"
  | "SUBMITTED"
  | "ACKED"
  | "PARTIAL_FILL"
  | "FILLED"
  | "RISK_REJECTED"
  | "BROKER_REJECTED"
  | "CANCELLED";

export interface OmsOrder {
  id: string;
  client_order_id: string;
  account_id: string;
  symbol: string;
  exchange: string;
  segment: string;
  product_type: OrderProduct;
  side: OrderSide;
  order_type: OrderType;
  qty: number;
  filled_qty: number;
  limit_price: number | null;
  ltp: number;
  status: OrderStatus;
  rejection_reason: string | null;
  rejection_rule: string | null;
  broker_order_id: string | null;
  algo_id: string | null;
  strategy_version: string | null;
  signal_id: string | null;
  created_at: number | null;
  updated_at: number | null;
}

export interface PlaceOrderRequest {
  client_order_id: string;
  symbol: string;
  exchange?: string;
  segment?: string;
  product_type?: OrderProduct;
  side: OrderSide;
  order_type?: OrderType;
  qty: number;
  limit_price?: number | null;
  ltp: number;
  spread_pct?: number;
  l1_depth_empty?: boolean;
  stop_loss_price?: number | null;
  target_price?: number | null;
  amo?: boolean;
  lot_size?: number;
  algo_id?: string | null;
  strategy_version?: string | null;
  signal_id?: string | null;
}

export interface RiskSettings {
  account_id: string;
  max_var_pct: number;
  gnn_sensitivity: "CONSERVATIVE" | "BALANCED" | "AGGRESSIVE";
  daily_drawdown_limit_pct: number;
  max_order_notional: number;
  max_open_positions: number;
  auto_hedge_enabled: boolean;
  trading_halted: boolean;
}

export interface KillSwitchResult {
  trading_halted: boolean;
  cancelled_orders: number;
  elapsed_ms: number;
}

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function buildHeaders(init?: RequestInit): Headers {
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  if (init?.body) headers.set("Content-Type", "application/json");
  return headers;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${getApiBaseUrl()}${path}`, { ...init, headers: buildHeaders(init) });
  if (!response.ok) {
    let detail = `Request failed (${response.status}).`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body?.detail === "string") {
        detail = body.detail;
      } else if (Array.isArray(body?.detail)) {
        detail = body.detail
          .map((item) => (item && typeof item === "object" && "msg" in item ? String(item.msg) : String(item)))
          .join("; ");
      }
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

export function newClientOrderId(prefix = "web"): string {
  const cryptoObj = typeof globalThis !== "undefined" ? globalThis.crypto : undefined;
  const random =
    cryptoObj && typeof cryptoObj.randomUUID === "function"
      ? cryptoObj.randomUUID().replace(/-/g, "").slice(0, 16)
      : Math.random().toString(36).slice(2, 14);
  return `${prefix}-${Date.now().toString(36)}-${random}`.slice(0, 64);
}

export async function placeOrder(input: PlaceOrderRequest): Promise<OmsOrder> {
  return request<OmsOrder>("/api/v1/orders", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export async function listOrders(): Promise<OmsOrder[]> {
  const data = await request<{ orders: OmsOrder[] }>("/api/v1/orders");
  return Array.isArray(data.orders) ? data.orders : [];
}

export async function getOrder(orderId: string): Promise<OmsOrder> {
  return request<OmsOrder>(`/api/v1/orders/${encodeURIComponent(orderId)}`);
}

export async function getRiskSettings(): Promise<RiskSettings> {
  return request<RiskSettings>("/api/v1/risk/settings");
}

export async function updateRiskSettings(
  settings: Omit<RiskSettings, "account_id" | "trading_halted">,
): Promise<RiskSettings> {
  return request<RiskSettings>("/api/v1/risk/settings", {
    method: "PUT",
    body: JSON.stringify(settings),
  });
}

export async function triggerKillSwitch(): Promise<KillSwitchResult> {
  return request<KillSwitchResult>("/api/v1/risk/kill-switch", { method: "POST" });
}

export async function exportAuditCsv(): Promise<string> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/audit/export?fmt=csv`);
  if (!response.ok) {
    throw new ApiError(response.status, `Audit export failed (${response.status}).`);
  }
  return response.text();
}
