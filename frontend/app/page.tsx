"use client";

import React from "react";
import { usePortfolioStore } from "../store/usePortfolioStore";
import { RiskHeatmap } from "../components/RiskHeatmap";
import { IndianMarketWidget } from "../components/IndianMarketWidget";
import { TradingTerminal } from "../components/fno";
import { StrategyLab } from "../components/StrategyLab";
import { AddPositionModal } from "../components/AddPositionModal";
import { PortfolioImportModal } from "../components/PortfolioImportModal";
import { 
  ShieldCheck, 
  Zap, 
  Plus, 
  Upload, 
  Trash2, 
  ArrowUpRight, 
  ArrowDownRight, 
  Layers, 
  Activity, 
  User, 
  RefreshCw 
} from "lucide-react";
import { AiUniverseAuditView } from "../components/trading/AiUniverseAuditView";
import { LivePortfolioLab } from "../components/trading/LivePortfolioLab";
import { WatchlistAuditView } from "../components/trading/WatchlistAuditView";
import { SebiSurveillanceView } from "../components/trading/SebiSurveillanceView";
import { AlphaForecasterView } from "../components/trading/AlphaForecasterView";
import { WorkstationSettingsView } from "../components/WorkstationSettingsView";
import { SystemGraphView } from "../components/SystemGraphView";
import { OrdersBlotter } from "../components/trading/OrdersBlotter";
import { CustomerLoginModal } from "../components/CustomerLoginModal";
import { LiveTickPrice } from "../components/common/LiveTickPrice";
import { EquityTerminalView } from "../components/trading/EquityTerminalView";


export default function Home() {
  const { 
    portfolio, 
    activeTab, 
    setActiveTab,
    setSelectedFnoSymbol,
    setIsAddPositionOpen, 
    setIsImportModalOpen, 
    clearPortfolio, 
    deletePosition,
    currentCustomer,
    setIsCustomerLoginModalOpen,
    refreshCustomerPortfolioLive,
    isLiveSyncing,
    lastLiveSyncTime
  } = usePortfolioStore();

  if (activeTab === "equity_terminal") {
    return (
      <div key="equity_terminal" className="w-full max-w-[1700px] mx-auto animate-fade-in-up">
        <EquityTerminalView />
      </div>
    );
  }

  if (activeTab === "watchlist") {
    return (
      <div key="watchlist" className="w-full max-w-[1600px] mx-auto animate-fade-in-up">
        <WatchlistAuditView />
      </div>
    );
  }

  if (activeTab === "portfolio_lab") {
    return (
      <div key="portfolio_lab" className="w-full max-w-[1600px] mx-auto animate-fade-in-up">
        <LivePortfolioLab />
      </div>
    );
  }

  if (activeTab === "ai_audit") {
    return (
      <div key="ai_audit" className="w-full max-w-[1600px] mx-auto animate-fade-in-up">
        <AiUniverseAuditView 
          onOpenOrderModal={(sym, side) => {
            setSelectedFnoSymbol(sym);
            setActiveTab("fno_terminal");
          }} 
        />
      </div>
    );
  }

  if (activeTab === "orders") {
    return (
      <div key="orders" className="w-full max-w-[1600px] mx-auto animate-fade-in-up">
        <OrdersBlotter />
      </div>
    );
  }

  if (activeTab === "sebi_surveillance") {
    return (
      <div key="sebi_surveillance" className="w-full max-w-[1600px] mx-auto animate-fade-in-up">
        <SebiSurveillanceView />
      </div>
    );
  }

  if (activeTab === "alpha_forecaster") {
    return (
      <div key="alpha_forecaster" className="w-full max-w-[1600px] mx-auto animate-fade-in-up">
        <AlphaForecasterView />
      </div>
    );
  }

  if (activeTab === "settings") {
    return (
      <div key="settings" className="w-full max-w-[1600px] mx-auto animate-fade-in-up">
        <WorkstationSettingsView />
      </div>
    );
  }

  if (activeTab === "fno_terminal") {
    return (
      <div key="fno_terminal" className="w-full max-w-[1600px] mx-auto animate-fade-in-up">
        <TradingTerminal />
      </div>
    );
  }

  if (activeTab === "nse_market") {
    return (
      <div key="nse_market" className="space-y-6 max-w-[1600px] mx-auto animate-fade-in-up">
        <IndianMarketWidget />
        <AddPositionModal />
        <PortfolioImportModal />
      </div>
    );
  }

  if (activeTab === "gnn_risk") {
    return (
      <div key="gnn_risk" className="space-y-6 max-w-[1600px] mx-auto animate-fade-in-up">
        <RiskHeatmap />
      </div>
    );
  }

  if (activeTab === "strategy") {
    return (
      <div key="strategy" className="space-y-6 max-w-[1600px] mx-auto animate-fade-in-up">
        <StrategyLab />
      </div>
    );
  }

  if (activeTab === "system_graph") {
    return (
      <div key="system_graph" className="space-y-6 max-w-[1600px] mx-auto animate-fade-in-up">
        <SystemGraphView />
      </div>
    );
  }

  return (
    <div key="overview_dashboard" className="space-y-6 max-w-[1600px] mx-auto text-[#F2F0E8] font-sans animate-fade-in-up">
      {/* Refined Page Header Module */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-white/[0.065] pb-4">
        <div>
          <div className="text-[10px] font-mono text-[#159570] font-semibold tracking-wider uppercase mb-1">
            YOUR PORTFOLIO
          </div>
          <h2 className="text-xl md:text-2xl font-bold font-sans tracking-tight text-[#F2F0E8]">
            OVERVIEW
          </h2>
          <p className="text-xs text-[#A7ADA8] font-sans mt-0.5">
            Your holdings with live prices, today's move and overall market risk in one place.
          </p>
        </div>

        <div className="flex items-center space-x-2.5 text-xs font-mono">
          <div className="flex items-center space-x-2 bg-[#111614] border border-white/[0.065] rounded-sm px-2.5 py-1.5 shadow-sm">
            <Zap className={`h-3.5 w-3.5 ${currentCustomer && lastLiveSyncTime ? "text-[#159570]" : "text-[#68716C]"}`} />
            <span className="text-[#A7ADA8] font-medium text-[11px]">
              {currentCustomer ? (lastLiveSyncTime ? "PRICES: SYNCED" : "PRICES: NOT SYNCED") : "PRICES: LOCAL"}
            </span>
          </div>
          <div className="flex items-center space-x-2 bg-[#111614] border border-white/[0.065] rounded-sm px-2.5 py-1.5 shadow-sm">
            <ShieldCheck className={`h-3.5 w-3.5 ${currentCustomer ? "text-[#159570]" : "text-[#68716C]"}`} />
            <span className="text-[#A7ADA8] font-medium text-[11px]">
              {currentCustomer ? "ACCOUNT: CONNECTED" : "ACCOUNT: SIGN IN"}
            </span>
          </div>
        </div>
      </div>

      {/* Indian Market Feed & Benchmark Index Cards */}
      <IndianMarketWidget />

      {/* Institutional Portfolio Holdings Table with Customer Banner */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-4 md:p-5 shadow-sm space-y-4">
        
        {/* Customer Account & Live Yahoo Finance Synchronization Banner */}
        <div className="bg-[#0C100F] border border-white/[0.065] rounded-sm p-3 flex flex-col md:flex-row md:items-center justify-between gap-3">
          <div className="flex items-center space-x-3">
            <div className="h-8 w-8 rounded-full bg-[#159570]/15 border border-[#159570]/30 flex items-center justify-center font-bold text-xs text-[#159570]">
              {currentCustomer ? currentCustomer.name.charAt(0) : "U"}
            </div>
            <div>
              <div className="flex items-center space-x-2">
                <span className="text-xs font-semibold text-[#F2F0E8]">
                  {currentCustomer ? currentCustomer.name : "Personal Portfolio"}
                </span>
                <span className="text-[9px] font-mono px-1.5 py-0.2 rounded bg-[#161C19] text-[#C8A96B] border border-white/[0.065]">
                  {currentCustomer ? (currentCustomer.account_tier === "PRO_QUANT" ? "PRO" : currentCustomer.account_tier) : "LOCAL"}
                </span>
                <span className="text-[10px] text-[#68716C] font-mono hidden sm:inline">
                  ID: {currentCustomer ? currentCustomer.customer_id : "LOCAL"}
                </span>
              </div>
              <div className="text-[11px] text-[#A7ADA8] font-mono flex items-center space-x-2 mt-0.5">
                <span>Cash: ₹{Number(currentCustomer?.cash_balance ?? 500000).toLocaleString("en-IN")}</span>
                <span>•</span>
                <span>Net Equity: ₹{Number(portfolio.total_equity).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>
              </div>
            </div>
          </div>

          <div className="flex items-center space-x-2">
            <div className={`flex items-center space-x-1.5 bg-[#111614] border px-2.5 py-1 rounded text-[11px] font-mono ${currentCustomer && lastLiveSyncTime ? "border-[#159570]/30 text-[#159570]" : "border-white/[0.08] text-[#A7ADA8]"}`}>
              <span className="flex h-1.5 w-1.5 relative">
                {currentCustomer && lastLiveSyncTime && <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-[#159570] opacity-75"></span>}
                <span className={`relative inline-flex rounded-full h-1.5 w-1.5 ${currentCustomer && lastLiveSyncTime ? "bg-[#159570]" : "bg-[#68716C]"}`}></span>
              </span>
              <span>{currentCustomer ? (lastLiveSyncTime ? "PRICES SYNCED" : "NOT SYNCED") : "NO ACCOUNT LINKED"}</span>
              {lastLiveSyncTime && (
                <span className="text-[#A7ADA8] text-[10px] hidden sm:inline">({lastLiveSyncTime})</span>
              )}
            </div>

            <button
              onClick={() => currentCustomer ? refreshCustomerPortfolioLive() : setIsCustomerLoginModalOpen(true)}
              disabled={isLiveSyncing}
              className="flex items-center space-x-1.5 bg-[#161C19] hover:bg-[#1F2723] text-[#F2F0E8] border border-white/[0.08] px-2.5 py-1 rounded text-xs font-sans transition-all"
              title={currentCustomer ? "Fetch fresh live quotes from Yahoo Finance" : "Sign in to sync portfolio quotes"}
            >
              <RefreshCw className={`h-3 w-3 ${isLiveSyncing ? "animate-spin text-[#159570]" : "text-[#A7ADA8]"}`} />
              <span>{currentCustomer ? "Refresh Quotes" : "Connect Account"}</span>
            </button>

            <button
              onClick={() => setIsCustomerLoginModalOpen(true)}
              className="flex items-center space-x-1.5 bg-[#159570]/15 hover:bg-[#159570]/25 text-[#42A77A] border border-[#159570]/30 px-2.5 py-1 rounded text-xs font-sans transition-all"
            >
              <User className="h-3 w-3" />
              <span>Switch Account</span>
            </button>
          </div>
        </div>

        {/* Section Title & Action Buttons */}
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-white/[0.065] pb-3">
          <div>
            <h3 className="text-sm font-semibold font-sans text-[#F2F0E8] tracking-tight flex items-center space-x-2">
              <span>YOUR POSITIONS &amp; LEVERAGE</span>
              <span className="text-[10px] font-mono px-2 py-0.5 rounded-sm bg-[#161C19] text-[#A7ADA8] border border-white/[0.065]">
                {portfolio.positions.length} ACTIVE
              </span>
            </h3>
            <p className="text-xs text-[#A7ADA8] font-sans mt-0.5">
              Live mark-to-market valuations and net exposure updated in real-time from Yahoo Finance.
            </p>
          </div>

          <div className="flex items-center space-x-2">
            <button
              onClick={() => setIsAddPositionOpen(true)}
              className="flex items-center gap-1.5 bg-[#159570] hover:bg-[#0E6B50] text-[#F2F0E8] text-xs font-medium font-sans px-3 py-1.5 rounded-sm transition-all shadow-sm"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>Add Position</span>
            </button>
            <button
              onClick={() => setIsImportModalOpen(true)}
              className="flex items-center gap-1.5 bg-[#161C19] hover:bg-[#1B2420] text-[#F2F0E8] border border-white/[0.065] text-xs font-medium font-sans px-3 py-1.5 rounded-sm transition-all"
            >
              <Upload className="h-3.5 w-3.5 text-[#A7ADA8]" />
              <span>Import CSV</span>
            </button>
            {portfolio.positions.length > 0 && (
              <button
                onClick={() => {
                  if (confirm("Delete entire customer portfolio and remove all positions?")) {
                    clearPortfolio();
                  }
                }}
                className="flex items-center gap-1.5 bg-[#C45D62]/10 hover:bg-[#C45D62]/20 text-[#C45D62] border border-[#C45D62]/25 text-xs font-medium font-sans px-3 py-1.5 rounded-sm transition-all"
                title="Delete entire portfolio"
              >
                <Trash2 className="h-3.5 w-3.5" />
                <span>Delete Portfolio</span>
              </button>
            )}
          </div>
        </div>

        <div className="overflow-x-auto border border-white/[0.065] rounded-sm bg-[#0C100F]/60">
          <table className="w-full text-left text-xs font-sans">
            <thead>
              <tr className="bg-[#0C100F] text-[#A7ADA8] border-b border-white/[0.065] text-[11px] uppercase tracking-wider font-semibold">
                <th className="py-2.5 px-4 font-semibold">Symbol</th>
                <th className="py-2.5 px-3 font-semibold">Side</th>
                <th className="py-2.5 px-3 text-right font-semibold">Quantity</th>
                <th className="py-2.5 px-3 text-right font-semibold">Entry Price</th>
                <th className="py-2.5 px-3 text-right font-semibold">Current price</th>
                <th className="py-2.5 px-3 text-right font-semibold">Leverage</th>
                <th className="py-2.5 px-4 text-right font-semibold">Unrealized P&amp;L</th>
                <th className="py-2.5 px-3 text-center w-10"></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.04]">
              {portfolio.positions.map((pos, idx) => {
                return (
                  <tr 
                    key={`${pos.symbol}-${pos.side}-${idx}`} 
                    className="hover:bg-[#161C19] transition-colors duration-150 group"
                  >
                    <td className="py-3 px-4 font-semibold text-[#F2F0E8] font-mono flex items-center space-x-1.5">
                      <span>{pos.symbol}</span>
                      <span className="text-[9px] px-1 py-0.2 rounded-sm bg-[#161C19] text-[#A7ADA8] border border-white/[0.065] font-sans">
                        NSE
                      </span>
                    </td>
                    <td className="py-3 px-3">
                      <span className={`px-2 py-0.5 rounded-sm text-[10px] font-semibold font-mono ${
                        pos.side === "LONG" 
                          ? "bg-[#159570]/15 text-[#42A77A] border border-[#159570]/30" 
                          : "bg-[#C45D62]/10 text-[#C45D62] border border-[#C45D62]/25"
                      }`}>
                        {pos.side}
                      </span>
                    </td>
                    <td className="py-3 px-3 text-right font-mono text-[#F2F0E8] tabular-nums">
                      {pos.quantity}
                    </td>
                    <td className="py-3 px-3 text-right font-mono text-[#A7ADA8] tabular-nums">
                      <LiveTickPrice value={pos.entry_price} prefix="₹" />
                    </td>
                    <td className="py-3 px-3 text-right font-mono text-[#F2F0E8] font-semibold tabular-nums">
                      <LiveTickPrice value={pos.current_price} prefix="₹" />
                    </td>
                    <td className="py-3 px-3 text-right font-mono text-[#A7ADA8] tabular-nums">
                      {pos.leverage}x
                    </td>
                    <td className="py-3 px-4 text-right font-mono font-semibold tabular-nums">
                      <div className="flex items-center justify-end gap-1">
                        <LiveTickPrice
                          value={pos.unrealized_pnl}
                          formatter={(v) => `${Number(v) >= 0 ? "+" : "-"}₹${Math.abs(Number(v)).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`}
                          showDirectionIcon={true}
                          colorize={true}
                        />
                      </div>
                    </td>
                    <td className="py-3 px-3 text-center">
                      <button
                        onClick={() => deletePosition(pos.symbol)}
                        className="opacity-0 group-hover:opacity-100 p-1 text-[#68716C] hover:text-[#C45D62] hover:bg-[#C45D62]/10 rounded-sm transition-all"
                        title="Remove position"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </td>
                  </tr>
                );
              })}
              {portfolio.positions.length === 0 && (
                <tr>
                  <td colSpan={8} className="py-12 text-center text-[#A7ADA8] font-sans text-xs">
                    <div className="flex flex-col items-center justify-center space-y-3">
                      <div className="w-10 h-10 rounded-sm bg-[#161C19] border border-white/[0.065] flex items-center justify-center text-[#159570]">
                        <Layers className="h-5 w-5" />
                      </div>
                      <p className="text-[#F2F0E8] font-medium">
                        This customer&apos;s portfolio is empty. Add a position or select an account.
                      </p>
                      <div className="flex items-center space-x-3">
                        <button
                          onClick={() => setIsAddPositionOpen(true)}
                          className="px-3.5 py-1.5 rounded-sm bg-[#159570] hover:bg-[#0E6B50] text-[#F2F0E8] font-medium text-xs transition-colors shadow-sm"
                        >
                          + Add Position
                        </button>
                        <button
                          onClick={() => setIsCustomerLoginModalOpen(true)}
                          className="px-3.5 py-1.5 rounded-sm bg-[#161C19] hover:bg-[#1B2420] text-[#A7ADA8] hover:text-[#F2F0E8] border border-white/[0.065] font-medium text-xs transition-colors"
                        >
                          Switch Account
                        </button>
                      </div>
                    </div>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <AddPositionModal />
      <PortfolioImportModal />
      <CustomerLoginModal />
    </div>
  );
}
