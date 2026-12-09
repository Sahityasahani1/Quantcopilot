"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  listOrders,
  exportAuditCsv,
  ApiError,
  type OmsOrder,
} from "../../lib/oms";
import {
  ClipboardList,
  RefreshCw,
  Download,
  AlertTriangle,
  Loader2,
} from "lucide-react";

const POLL_MS = 5000;

type Filter = "ALL" | "FILLED" | "REJECTED" | "OPEN";

function formatTime(ts: number | null): string {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleTimeString("en-IN", { hour12: false });
}

function statusTone(status: OmsOrder["status"]): string {
  if (status === "FILLED") return "text-[#42A77A] bg-[#159570]/15 border-[#159570]/30";
  if (status === "RISK_REJECTED" || status === "BROKER_REJECTED")
    return "text-[#C45D62] bg-[#C45D62]/10 border-[#C45D62]/30";
  if (status === "CANCELLED") return "text-[#A7ADA8] bg-white/[0.04] border-white/[0.08]";
  return "text-[#B89655] bg-[#B89655]/10 border-[#B89655]/30";
}

function describeError(err: unknown): string {
  if (err instanceof ApiError) {
    return err.status === 401
      ? "Sign in to view this account's order blotter."
      : err.message;
  }
  if (err instanceof Error) return err.message;
  return "Failed to load orders.";
}

export const OrdersBlotter: React.FC = () => {
  const [orders, setOrders] = useState<OmsOrder[]>([]);
  const [filter, setFilter] = useState<Filter>("ALL");
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isExporting, setIsExporting] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setOrders(await listOrders());
      setError(null);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, POLL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const handleExport = async () => {
    setIsExporting(true);
    setError(null);
    try {
      const csv = await exportAuditCsv();
      const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `sebi-audit-${Date.now()}.csv`;
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setIsExporting(false);
    }
  };

  const counts = useMemo(() => {
    const filled = orders.filter((o) => o.status === "FILLED").length;
    const rejected = orders.filter(
      (o) => o.status === "RISK_REJECTED" || o.status === "BROKER_REJECTED",
    ).length;
    const open = orders.filter(
      (o) => !["FILLED", "RISK_REJECTED", "BROKER_REJECTED", "CANCELLED"].includes(o.status),
    ).length;
    return { filled, rejected, open };
  }, [orders]);

  const visible = useMemo(() => {
    if (filter === "FILLED") return orders.filter((o) => o.status === "FILLED");
    if (filter === "REJECTED")
      return orders.filter((o) => o.status === "RISK_REJECTED" || o.status === "BROKER_REJECTED");
    if (filter === "OPEN")
      return orders.filter(
        (o) => !["FILLED", "RISK_REJECTED", "BROKER_REJECTED", "CANCELLED"].includes(o.status),
      );
    return orders;
  }, [orders, filter]);

  return (
    <div className="space-y-5 max-w-[1600px] mx-auto font-sans text-[#F2F0E8]">
      {/* Header */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 shadow-sm flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="space-y-1">
          <div className="flex items-center space-x-2.5">
            <div className="h-6 w-6 rounded-sm bg-[#0C100F] border border-white/[0.065] flex items-center justify-center text-[#159570]">
              <ClipboardList className="h-3.5 w-3.5" />
            </div>
            <span className="text-[10px] font-mono text-[#159570] font-semibold tracking-wider uppercase">
              OMS · RMS · SEBI AUDIT
            </span>
          </div>
          <h2 className="text-xl font-bold tracking-tight uppercase">Order Blotter &amp; Audit Trail</h2>
          <p className="text-xs text-[#A7ADA8]">
            Account-scoped, idempotent order lifecycle with the exact RMS rejection rule for every blocked order.
          </p>
        </div>

        <div className="flex items-center space-x-2">
          <button
            onClick={load}
            className="flex items-center space-x-2 rounded-sm border border-white/[0.08] px-3 py-2 text-xs font-medium text-[#F2F0E8] hover:bg-[#161C19]"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isLoading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
          <button
            onClick={handleExport}
            disabled={isExporting}
            className="flex items-center space-x-2 rounded-sm bg-[#159570] px-3 py-2 text-xs font-semibold text-white hover:bg-[#0E6B50] disabled:opacity-60"
          >
            {isExporting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Download className="h-3.5 w-3.5" />
            )}
            <span>Export Audit CSV</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="flex items-start space-x-2 rounded-sm border border-[#C45D62]/30 bg-[#C45D62]/10 px-4 py-3 text-xs text-[#E8A0A4]">
          <AlertTriangle className="mt-0.5 h-4 w-4 flex-shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Stat cards */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs font-mono">
        {[
          { label: "TOTAL ORDERS", value: orders.length, tone: "text-[#F2F0E8]" },
          { label: "FILLED", value: counts.filled, tone: "text-[#42A77A]" },
          { label: "RMS REJECTED", value: counts.rejected, tone: "text-[#C45D62]" },
          { label: "OPEN", value: counts.open, tone: "text-[#B89655]" },
        ].map((card) => (
          <div
            key={card.label}
            className="rounded-sm border border-white/[0.065] bg-[#111614] px-4 py-3"
          >
            <div className="text-[10px] uppercase tracking-wider text-[#68716C]">{card.label}</div>
            <div className={`mt-1 text-lg font-semibold tabular-nums ${card.tone}`}>{card.value}</div>
          </div>
        ))}
      </div>

      {/* Filter tabs */}
      <div className="flex items-center space-x-1 bg-[#0C100F] border border-white/[0.06] rounded-sm p-1 w-fit">
        {(["ALL", "FILLED", "REJECTED", "OPEN"] as const).map((tab) => (
          <button
            key={tab}
            onClick={() => setFilter(tab)}
            className={`px-3 py-1.5 rounded-sm text-[10px] font-mono font-semibold tracking-wider transition-colors ${
              filter === tab
                ? "bg-[#161C19] text-[#F2F0E8] border border-white/[0.08]"
                : "text-[#68716C] hover:text-[#F2F0E8]"
            }`}
          >
            {tab}
          </button>
        ))}
      </div>

      {/* Table */}
      <div className="overflow-x-auto rounded-sm border border-white/[0.065] bg-[#111614]">
        <table className="w-full min-w-[1100px] text-left text-xs">
          <thead className="border-b border-white/[0.065] text-[10px] uppercase tracking-wider text-[#68716C] font-mono">
            <tr>
              <th className="px-3 py-2.5">Time</th>
              <th className="px-3 py-2.5">Client Order ID</th>
              <th className="px-3 py-2.5">Symbol</th>
              <th className="px-3 py-2.5">Side</th>
              <th className="px-3 py-2.5">Product</th>
              <th className="px-3 py-2.5 text-right">Qty / Filled</th>
              <th className="px-3 py-2.5">Status</th>
              <th className="px-3 py-2.5">RMS Rule</th>
              <th className="px-3 py-2.5">Broker Order</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-white/[0.04]">
            {visible.length === 0 ? (
              <tr>
                <td colSpan={9} className="px-4 py-10 text-center text-[#68716C]">
                  {isLoading
                    ? "Loading account orders…"
                    : "No orders yet. Place a paper order from the F&O desk or deploy a Strategy Lab signal."}
                </td>
              </tr>
            ) : (
              visible.map((order) => (
                <tr key={order.id} className="hover:bg-[#161C19]/60">
                  <td className="px-3 py-2.5 font-mono text-[#A7ADA8]">{formatTime(order.created_at)}</td>
                  <td className="px-3 py-2.5 font-mono text-[#A7ADA8]" title={order.client_order_id}>
                    {order.client_order_id.length > 22
                      ? `${order.client_order_id.slice(0, 22)}…`
                      : order.client_order_id}
                  </td>
                  <td className="px-3 py-2.5 font-medium text-[#F2F0E8]">{order.symbol}</td>
                  <td className={`px-3 py-2.5 font-mono font-semibold ${order.side === "BUY" ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                    {order.side}
                  </td>
                  <td className="px-3 py-2.5 font-mono text-[#A7ADA8]">{order.product_type}</td>
                  <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                    {order.qty.toLocaleString("en-IN")} / {order.filled_qty.toLocaleString("en-IN")}
                  </td>
                  <td className="px-3 py-2.5">
                    <span className={`inline-block rounded border px-2 py-0.5 text-[10px] font-mono font-semibold ${statusTone(order.status)}`}>
                      {order.status}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 font-mono text-[10px]">
                    {order.rejection_rule ? (
                      <span className="text-[#C45D62]" title={order.rejection_reason ?? undefined}>
                        {order.rejection_rule}
                      </span>
                    ) : (
                      <span className="text-[#68716C]">—</span>
                    )}
                  </td>
                  <td className="px-3 py-2.5 font-mono text-[10px] text-[#A7ADA8]">
                    {order.broker_order_id ?? "—"}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <p className="text-[10px] font-mono text-[#68716C]">
        Polls every {POLL_MS / 1000}s · idempotent client_order_id prevents duplicate fills · every rejection is written to the audit trail.
      </p>
    </div>
  );
};
