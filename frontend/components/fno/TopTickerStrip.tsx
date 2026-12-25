"use client";

import React, { useMemo } from "react";
import { ArrowUpRight, ArrowDownRight, AlertTriangle } from "lucide-react";
import { usePortfolioStore } from "../../store/usePortfolioStore";

export interface IndexItem {
  symbol: string;
  price: number | null;
  change: number | null;
  pct: number | null;
  isSimulated?: boolean;
}

interface TopTickerStripProps {
  indices?: IndexItem[];
}

const PREFERRED_ORDER = ["NIFTY 50", "SENSEX", "BANKNIFTY", "FINNIFTY", "INDIA VIX"];

const toIndexItem = (t: any, fallbackSymbol?: string): IndexItem => {
  const price = Number.isFinite(t?.price) && t.price > 0 ? Number(t.price) : null;
  let change: number | null = null;
  if (price !== null) {
    if (Number.isFinite(t?.change_pts)) {
      change = Number(t.change_pts);
    } else if (Number.isFinite(t?.prev_close) && t.prev_close > 0) {
      change = Number((price - Number(t.prev_close)).toFixed(2));
    }
  }
  let pct: number | null = null;
  if (Number.isFinite(t?.change_24h)) {
    pct = Number(t.change_24h);
  } else if (change !== null && Number.isFinite(t?.prev_close) && t.prev_close > 0) {
    pct = Number(((change / Number(t.prev_close)) * 100).toFixed(2));
  }
  return {
    symbol: fallbackSymbol || String(t?.symbol || "").replace("-EQ", ""),
    price,
    change,
    pct,
    isSimulated: Boolean(t?.is_simulated),
  };
};

export const TopTickerStrip: React.FC<TopTickerStripProps> = ({ indices }) => {
  const indianTickers = usePortfolioStore((s) => s.indianTickers);
  const isSimulatedFeed = usePortfolioStore((s) => s.isSimulatedFeed);

  const items = useMemo<IndexItem[]>(() => {
    if (indices && indices.length > 0) return indices;
    const map = (indianTickers || {}) as Record<string, any>;
    const findTicker = (sym: string): any => {
      if (map[sym]) return map[sym];
      const compact = sym.replace(/\s+/g, "");
      if (map[compact]) return map[compact];
      if (sym === "NIFTY 50" && (map.NIFTY50 || map.NIFTY)) return map.NIFTY50 || map.NIFTY;
      if (sym === "BANKNIFTY" && map["BANK NIFTY"]) return map["BANK NIFTY"];
      return undefined;
    };

    const live: IndexItem[] = [];
    const seen = new Set<string>();
    for (const sym of PREFERRED_ORDER) {
      const ticker = findTicker(sym);
      if (!ticker) continue;
      const item = toIndexItem(ticker, sym);
      if (item.price === null) continue;
      live.push(item);
      seen.add(item.symbol);
    }
    for (const ticker of Object.values(map)) {
      if (live.length >= 8) break;
      const connected = ticker?.connection_status;
      const symbol = String(ticker?.symbol || "").replace("-EQ", "");
      if (seen.has(symbol)) continue;
      const isIndexLike = String(ticker?.type || "").toUpperCase() === "INDEX" || PREFERRED_ORDER.includes(symbol);
      if (!isIndexLike || connected === false) continue;
      const item = toIndexItem(ticker);
      if (item.price === null) continue;
      live.push(item);
      seen.add(symbol);
    }

    if (live.length > 0) return live;
    return PREFERRED_ORDER.slice(0, 4).map((sym) => ({
      symbol: sym,
      price: null,
      change: null,
      pct: null,
      isSimulated: false,
    }));
  }, [indices, indianTickers]);

  const simulated =
    Boolean(indices && indices.some((i) => i.isSimulated)) ||
    isSimulatedFeed ||
    Object.values((indianTickers || {}) as Record<string, any>).some((t) => Boolean(t?.is_simulated));

  return (
    <div className="flex items-center overflow-x-auto space-x-6 px-4 py-2 bg-[#0C100F] border-b border-white/[0.065] text-xs shrink-0 select-none font-mono">
      {simulated && (
        <div
          className="flex items-center gap-1.5 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[#C8A96B] bg-[#C8A96B]/10 border border-[#C8A96B]/30 rounded-[2px] shrink-0"
          role="status"
          aria-label="Simulated or delayed reference feed"
        >
          <AlertTriangle className="h-3 w-3" />
          <span>SIMULATED / DELAYED REFERENCE</span>
        </div>
      )}
      {items.map((idx) => {
        const hasPrice = idx.price !== null && Number.isFinite(idx.price);
        const hasChange = idx.change !== null && idx.pct !== null;
        const isPos = (idx.change ?? 0) >= 0;
        return (
          <div key={idx.symbol} className="flex items-center space-x-2 shrink-0">
            <span className="font-semibold text-[#F2F0E8]">{idx.symbol}</span>
            <span className="text-[#F2F0E8] font-medium tabular-nums">
              {hasPrice ? `₹${Number(idx.price).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : "--"}
            </span>
            {hasChange ? (
              <span className={`flex items-center text-[11px] font-semibold tabular-nums ${isPos ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                {isPos ? <ArrowUpRight className="h-3 w-3" /> : <ArrowDownRight className="h-3 w-3" />}
                {isPos ? "+" : ""}{Number(idx.change).toFixed(2)} ({isPos ? "+" : ""}{Number(idx.pct).toFixed(2)}%)
              </span>
            ) : (
              <span className="text-[11px] font-semibold text-[#68716C] tabular-nums">--</span>
            )}
          </div>
        );
      })}
    </div>
  );
};
