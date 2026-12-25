"use client";

import React, { useState, useMemo } from "react";
import { Search, ShieldCheck, AlertTriangle } from "lucide-react";
import { MarketDepth, GNNContagionSignal } from "../../types";
import { usePortfolioStore } from "../../store/usePortfolioStore";

interface MarketDepthWatchlistProps {
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
  marketDepth: MarketDepth | null;
  gnnSignal: GNNContagionSignal | null;
}

const WATCHLIST_UNIVERSE: { symbol: string; isIndex: boolean }[] = [
  { symbol: "NIFTY 50", isIndex: true },
  { symbol: "BANKNIFTY", isIndex: true },
  { symbol: "SENSEX", isIndex: true },
  { symbol: "RELIANCE", isIndex: false },
  { symbol: "TCS", isIndex: false },
  { symbol: "HDFCBANK", isIndex: false },
  { symbol: "INFY", isIndex: false },
  { symbol: "TATAMOTORS", isIndex: false },
  { symbol: "SBIN", isIndex: false },
  { symbol: "TATASTEEL", isIndex: false },
  { symbol: "BEL", isIndex: false }
];

export const MarketDepthWatchlist: React.FC<MarketDepthWatchlistProps> = ({
  selectedSymbol,
  onSelectSymbol,
  marketDepth,
  gnnSignal
}) => {
  const { indianTickers } = usePortfolioStore();
  const [activeSideTab, setActiveSideTab] = useState<"WATCHLIST" | "DEPTH" | "RISK">("WATCHLIST");
  const [searchQuery, setSearchQuery] = useState("");

  const watchlistUniverse = useMemo(
    () =>
      WATCHLIST_UNIVERSE.map((item) => {
        const compact = item.symbol.replace(/\s+/g, "");
        const live = indianTickers[item.symbol] || indianTickers[compact] || (item.symbol === "NIFTY 50" ? indianTickers.NIFTY50 : undefined);
        const price = live && Number.isFinite(live.price) && live.price > 0 ? Number(live.price) : null;
        let change: number | null = null;
        if (live && Number.isFinite(live.change_24h)) {
          change = Number(live.change_24h);
        } else if (live && price !== null && Number.isFinite(live.prev_close) && Number(live.prev_close) > 0) {
          change = Number((((price - Number(live.prev_close)) / Number(live.prev_close)) * 100).toFixed(2));
        }
        return {
          symbol: item.symbol,
          price,
          change,
          isIndex: item.isIndex
        };
      }),
    [indianTickers]
  );

  const filteredWatchlist = watchlistUniverse.filter((item) =>
    item.symbol.toLowerCase().includes(searchQuery.toLowerCase())
  );

  const hasLiveDepth = Boolean(
    marketDepth &&
      !marketDepth.is_simulated &&
      Array.isArray(marketDepth.bids) &&
      marketDepth.bids.length > 0 &&
      Array.isArray(marketDepth.asks) &&
      marketDepth.asks.length > 0
  );

  const systemic = Number.isFinite(gnnSignal?.systemic_contagion) ? Number(gnnSignal?.systemic_contagion) : null;
  const gammaProb = Number.isFinite(gnnSignal?.gamma_squeeze_prob) ? Number(gnnSignal?.gamma_squeeze_prob) : null;
  const ivDrift = Number.isFinite(gnnSignal?.predicted_iv_drift) ? Number(gnnSignal?.predicted_iv_drift) : null;
  const highRiskNodes = Array.isArray(gnnSignal?.high_risk_nodes) ? gnnSignal!.high_risk_nodes : [];

  return (
    <aside className="w-72 bg-[#0C100F] flex flex-col text-xs font-mono select-none shrink-0 border-l border-white/[0.065]">
      <div className="flex border-b border-white/[0.065] shrink-0">
        {(["WATCHLIST", "DEPTH", "RISK"] as const).map((tab) => (
          <button
            key={tab}
            onClick={() => setActiveSideTab(tab)}
            className={`flex-1 py-2 font-medium text-[10px] transition-colors ${
              activeSideTab === tab ? "bg-[#111614] text-[#F2F0E8] border-b-2 border-[#159570]" : "text-[#68716C] hover:text-[#A7ADA8]"
            }`}
          >
            {tab}
          </button>
        ))}
      </div>

      {activeSideTab === "WATCHLIST" && (
        <div className="flex-1 flex flex-col overflow-hidden">
          <div className="p-2 border-b border-white/[0.065] shrink-0">
            <div className="flex items-center bg-[#111614] rounded-sm px-2 py-1 border border-white/[0.065]">
              <Search className="h-3.5 w-3.5 text-[#68716C] mr-2" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search Stocks, F&O..."
                className="bg-transparent text-[#F2F0E8] placeholder-[#68716C] text-xs outline-none w-full"
              />
            </div>
          </div>

          <div className="flex-1 overflow-y-auto divide-y divide-white/[0.04]">
            {filteredWatchlist.map((item) => {
              const hasPrice = item.price !== null;
              const hasChange = item.change !== null;
              const isPos = (item.change ?? 0) >= 0;
              const isSelected = selectedSymbol === item.symbol;
              return (
                <div
                  key={item.symbol}
                  onClick={() => onSelectSymbol(item.symbol)}
                  className={`flex items-center justify-between p-2.5 cursor-pointer transition-colors ${
                    isSelected ? "bg-[#161C19] border-l-2 border-[#159570]" : "hover:bg-[#161C19]"
                  }`}
                >
                  <div>
                    <div className="font-semibold text-[#F2F0E8]">{item.symbol}</div>
                    <div className="text-[10px] text-[#68716C]">{item.isIndex ? "NSE Index" : "NSE Equity"}</div>
                  </div>
                  <div className="text-right">
                    <div className="font-semibold text-[#F2F0E8] tabular-nums">
                      {hasPrice ? `₹${Number(item.price).toFixed(2)}` : "--"}
                    </div>
                    <div className={`text-[10px] font-medium tabular-nums ${hasChange ? (isPos ? "text-[#42A77A]" : "text-[#C45D62]") : "text-[#68716C]"}`}>
                      {hasChange ? `${isPos ? "+" : ""}${Number(item.change).toFixed(2)}%` : "--"}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {activeSideTab === "DEPTH" && (
        <div className="p-3 space-y-3 flex-1 overflow-y-auto">
          <div className="text-[10px] text-[#A7ADA8] font-semibold uppercase">
            5-LEVEL ORDER DEPTH ({selectedSymbol})
          </div>
          {hasLiveDepth && marketDepth ? (
            <div className="grid grid-cols-2 gap-2 text-[10px]">
              <div>
                <div className="text-[#42A77A] font-semibold border-b border-white/[0.065] pb-1 mb-1">BID (BUY)</div>
                {marketDepth.bids.slice(0, 5).map((b, i) => (
                  <div key={i} className="flex justify-between py-0.5 text-[#A7ADA8] tabular-nums">
                    <span>{Number(b.price).toFixed(2)}</span>
                    <span className="text-[#42A77A] font-medium">{b.qty}</span>
                  </div>
                ))}
              </div>

              <div>
                <div className="text-[#C45D62] font-semibold border-b border-white/[0.065] pb-1 mb-1">ASK (SELL)</div>
                {marketDepth.asks.slice(0, 5).map((a, i) => (
                  <div key={i} className="flex justify-between py-0.5 text-[#A7ADA8] tabular-nums">
                    <span>{Number(a.price).toFixed(2)}</span>
                    <span className="text-[#C45D62] font-medium">{a.qty}</span>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div className="bg-[#111614] border border-[#C8A96B]/30 rounded-sm p-3 space-y-1.5 text-[10px] text-[#A7ADA8] leading-relaxed">
              <div className="flex items-center gap-1.5 text-[#C8A96B] font-semibold uppercase tracking-wider">
                <AlertTriangle className="h-3.5 w-3.5" />
                {marketDepth?.is_simulated ? "SIMULATED / DELAYED REFERENCE" : "LIVE DEPTH UNAVAILABLE"}
              </div>
              <div>
                {marketDepth?.is_simulated
                  ? "Only simulated reference depth is present for this symbol, so order-book rows are hidden."
                  : `No live broker Level-2 order book is connected for ${selectedSymbol}.`}
              </div>
              <div className="text-[#68716C]">Synthetic bid/ask rows are never shown.</div>
            </div>
          )}
        </div>
      )}

      {activeSideTab === "RISK" && (
        <div className="p-3 space-y-3 flex-1 overflow-y-auto">
          <div className="text-[10px] text-[#159570] font-semibold uppercase flex items-center gap-1">
            <ShieldCheck className="h-3.5 w-3.5" /> SPILLOVER RISK
          </div>
          {!gnnSignal ? (
            <div className="bg-[#111614] p-2.5 rounded-sm border border-white/[0.065] text-[10px] text-[#68716C] leading-relaxed">
              Live GNN contagion signal is unavailable. No reference risk values are displayed.
            </div>
          ) : (
            <div className="bg-[#111614] p-2.5 rounded-sm border border-white/[0.065] space-y-2 text-[11px]">
              <div className="flex justify-between">
                <span className="text-[#68716C]">Market spillover:</span>
                <span className="text-[#B89655] font-semibold">
                  {systemic !== null ? systemic.toFixed(2) : "--"} ({gnnSignal.contagion_status || "--"})
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-[#68716C]">Sharp move risk:</span>
                <span className="text-[#42A77A] font-semibold">
                  {gammaProb !== null ? `${(gammaProb * 100).toFixed(0)}%` : "--"}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-[#68716C]">Volatility change:</span>
                <span className="text-[#F2F0E8] font-semibold">
                  {ivDrift !== null ? `${ivDrift >= 0 ? "+" : ""}${ivDrift.toFixed(2)} vol pts` : "--"}
                </span>
              </div>
              <div className="pt-2 border-t border-white/[0.065]">
                <div className="text-[10px] text-[#68716C] mb-1">Most at-risk stocks:</div>
                {highRiskNodes.length > 0 ? (
                  <div className="flex flex-wrap gap-1">
                    {highRiskNodes.map((sym) => (
                      <span key={sym} className="px-1.5 py-0.5 bg-[#C45D62]/10 border border-[#C45D62]/25 text-[#C45D62] rounded-sm text-[10px] font-semibold">
                        {sym}
                      </span>
                    ))}
                  </div>
                ) : (
                  <div className="text-[10px] text-[#68716C]">No high-risk stocks reported for this session.</div>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </aside>
  );
};
