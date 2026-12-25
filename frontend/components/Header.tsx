"use client";

import React, { useEffect, useState, useMemo } from "react";
import { usePortfolioStore } from "../store/usePortfolioStore";
import { 
  ShieldCheck, 
  ShieldAlert, 
  Clock, 
  Search, 
  User, 
  RefreshCw,
  Radio,
  ArrowUpRight,
  ArrowDownRight,
  Activity,
  Menu,
  X
} from "lucide-react";
import { CommandPalette } from "./CommandPalette";
import { CustomerLoginModal } from "./CustomerLoginModal";
import { LiveTickPrice } from "./common/LiveTickPrice";

interface BenchmarkDef {
  key: string;
  symbol: string;
}

const BENCHMARKS: BenchmarkDef[] = [
  { key: "NIFTY 50", symbol: "NIFTY 50" },
  { key: "BANKNIFTY", symbol: "BANKNIFTY" },
  { key: "FINNIFTY", symbol: "FINNIFTY" },
  { key: "SENSEX", symbol: "SENSEX" },
  { key: "INDIA VIX", symbol: "INDIA VIX" }
];

interface HeaderProps {
  isMobileNavOpen?: boolean;
  onToggleNavigation?: () => void;
}

export const Header: React.FC<HeaderProps> = ({
  isMobileNavOpen = false,
  onToggleNavigation
}) => {
  const { 
    gnnRisk, 
    connectionStatus, 
    marketStatus,
    isSimulatedFeed,
    indianTickers,
    fetchMarketData,
    fetchPortfolioSummary,
    initLiveFeed,
    hydrateFromStorage,
    fetchSavedPositionsFromBackend,
    fetchGnnRiskMetrics,
    currentCustomer,
    setIsCustomerLoginModalOpen,
    refreshCustomerPortfolioLive,
    isLiveSyncing
  } = usePortfolioStore();

  const [istTime, setIstTime] = useState<string>("");
  const [isPaletteOpen, setIsPaletteOpen] = useState(false);

  // Client hydration from localStorage, backend sync & daily GNN index fetch
  useEffect(() => {
    hydrateFromStorage();
    fetchSavedPositionsFromBackend();
    fetchPortfolioSummary();
    fetchGnnRiskMetrics();
  }, [hydrateFromStorage, fetchSavedPositionsFromBackend, fetchPortfolioSummary, fetchGnnRiskMetrics]);

  // Global Ctrl+K / Cmd+K keyboard shortcut
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setIsPaletteOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  // Live IST Clock Tick
  useEffect(() => {
    const updateTime = () => {
      const now = new Date();
      const options: Intl.DateTimeFormatOptions = {
        timeZone: "Asia/Kolkata",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: true
      };
      setIstTime(new Intl.DateTimeFormat("en-IN", options).format(now) + " IST");
    };

    updateTime();
    const interval = setInterval(updateTime, 1000);
    return () => clearInterval(interval);
  }, []);

  // Poll real market quotes and market status every 10 seconds, and connect live WebSocket feed
  useEffect(() => {
    fetchMarketData();
    initLiveFeed();
    const pollInterval = setInterval(() => {
      fetchMarketData();
    }, 10000);
    return () => clearInterval(pollInterval);
  }, [fetchMarketData, initLiveFeed]);

  const isMarketOpen = marketStatus ? marketStatus.is_market_open : false;
  const isPreOpen = marketStatus?.status === "PRE_OPEN";
  const isHoliday = marketStatus?.status === "HOLIDAY";

  // Real-time Marquee data enriched from live store only (no static fallback numbers)
  const marqueeItems = useMemo(() => {
    return BENCHMARKS.map((item) => {
      const compact = item.symbol.replace(/\s+/g, "");
      const live = indianTickers[item.key] || indianTickers[item.symbol] || indianTickers[compact];
      const price = live && Number.isFinite(live.price) && live.price > 0 ? live.price : null;
      let pts: number | null = null;
      if (price !== null) {
        if (Number.isFinite(live?.change_pts)) {
          pts = Number(live?.change_pts);
        } else if (Number.isFinite(live?.prev_close) && Number(live?.prev_close) > 0) {
          pts = Number((price - Number(live?.prev_close)).toFixed(2));
        }
      }
      let pct: number | null = null;
      if (Number.isFinite(live?.change_24h)) {
        pct = Number(live?.change_24h);
      } else if (pts !== null && Number.isFinite(live?.prev_close) && Number(live?.prev_close) > 0) {
        pct = Number(((pts / Number(live?.prev_close)) * 100).toFixed(2));
      }
      return {
        symbol: item.symbol,
        price,
        pts,
        pct,
        isPositive: (pts ?? 0) >= 0
      };
    });
  }, [indianTickers]);

  return (
    <>
      <header className="relative z-50 flex h-[3.25rem] w-full shrink-0 items-center justify-between border-b border-white/[0.065] bg-[#0C100F] px-2.5 text-[#F2F0E8] specular-border transition-colors duration-200 sm:px-3 md:h-14 md:px-5">
        
        {/* ================================================================= */}
        {/* LEFT: BRAND IDENTITY, WS TELEMETRY & MARKET BEACON                */}
        {/* ================================================================= */}
        <div className="flex min-w-0 shrink-0 items-center space-x-2 sm:space-x-2.5 md:space-x-3">
          <button
            type="button"
            onClick={onToggleNavigation}
            aria-label={isMobileNavOpen ? "Close navigation" : "Open navigation"}
            aria-expanded={isMobileNavOpen}
            aria-controls="primary-navigation"
            className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-md border border-white/[0.08] bg-[#111614] text-[#A7ADA8] transition-colors hover:bg-[#1B2420] hover:text-[#F2F0E8] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#159570] md:hidden"
          >
            {isMobileNavOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
          </button>
          {/* Institutional Brand Lockup */}
          <div className="flex items-center space-x-2">
            <div className="h-7 w-7 rounded-[3px] bg-[#111614] border border-white/[0.09] flex items-center justify-center font-bold text-xs tracking-wider shadow-inner">
              <span className="text-[#159570]">Q</span>
              <span className="text-[#C8A96B]">C</span>
            </div>
            <div className="flex items-baseline space-x-1.5">
              <span className="text-[11px] font-semibold tracking-tight text-[#F2F0E8] font-sans sm:text-[13px]">
                QUANTCOPILOT
              </span>
              <span className="hidden rounded-[2px] border border-[#C8A96B]/25 bg-[#C8A96B]/12 px-1.5 py-0.2 font-mono text-[9px] font-medium uppercase tracking-wider text-[#C8A96B] sm:inline">
                AI
              </span>
            </div>
          </div>

          <div className="h-4 w-[1px] bg-white/[0.065] hidden sm:block" />

          {/* Live Indian Stock Market Session Badge - Restrained Institutional */}
          <div className="hidden items-center space-x-2.5 rounded-md border border-white/[0.065] bg-[#111614] px-2.5 py-1 text-xs transition-all duration-200 lg:flex">
            <span className="flex h-1.5 w-1.5 relative">
              {isMarketOpen ? (
                <span className="inline-flex rounded-full h-1.5 w-1.5 bg-[#159570]" />
              ) : isPreOpen ? (
                <span className="inline-flex rounded-full h-1.5 w-1.5 bg-[#B89655]" />
              ) : isHoliday ? (
                <span className="inline-flex rounded-full h-1.5 w-1.5 bg-[#C45D62]" />
              ) : (
                <span className="inline-flex rounded-full h-1.5 w-1.5 bg-[#68716C]" />
              )}
            </span>

            <span className="font-sans text-[11px] font-medium text-[#A7ADA8] tracking-wide" title={marketStatus?.message || ""}>
              {isMarketOpen
                ? "NSE ● MARKET OPEN"
                : isPreOpen
                ? "NSE ● PRE-OPEN"
                : isHoliday
                ? "NSE ● HOLIDAY"
                : "NSE ● MARKET CLOSED"}
            </span>

            <span className="text-[#68716C]/60">|</span>

            <div className="flex items-center space-x-1.5 text-[#68716C] font-mono text-[11px] tabular-nums">
              <Clock className="h-3 w-3 text-[#68716C]" />
              <span className="text-[#A7ADA8]">{istTime || "IST"}</span>
            </div>
          </div>

          {/* Market Status Beacon */}
          <div className="hidden items-center space-x-1.5 rounded-[3px] border border-white/[0.065] bg-[#111614] px-2 py-0.5 font-sans text-[10px] 2xl:flex">
            <span className={`h-1.5 w-1.5 rounded-full ${
              isMarketOpen ? "bg-[#42A77A]" : isPreOpen ? "bg-[#B89655]" : "bg-[#68716C]"
            }`} />
            <span className="text-[#A7ADA8] font-medium uppercase tracking-wider text-[10px]">
              {isMarketOpen ? "OPEN" : isPreOpen ? "PRE-OPEN" : "CLOSED"}
            </span>
          </div>
        </div>

        {/* ================================================================= */}
        {/* CENTER: HIGH-DENSITY LIVE MARQUEE BENCHMARK TICKER                */}
        {/* ================================================================= */}
        <div className="mx-2 hidden min-w-0 max-w-[580px] flex-1 select-none items-center space-x-4 overflow-x-auto whitespace-nowrap rounded-[3px] border border-white/[0.04] bg-[#080A09]/70 px-3 py-1 font-mono text-[11px] 2xl:flex">
          {marqueeItems.map((idx) => {
            return (
              <div key={idx.symbol} className="flex items-center space-x-1.5 shrink-0 whitespace-nowrap">
                <span className="font-medium text-[#68716C] text-[10px]">{idx.symbol}</span>
                <span className="font-semibold text-[#F2F0E8] tabular-nums">
                  {idx.price !== null ? (
                    <LiveTickPrice
                      value={idx.price}
                      formatter={(v) => `₹${Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`}
                    />
                  ) : (
                    "--"
                  )}
                </span>
                {idx.pts !== null && idx.pct !== null ? (
                  <span className={`flex items-center text-[10px] font-semibold tabular-nums px-1 py-0.2 rounded-[2px] ${
                    idx.isPositive
                      ? "text-[#42A77A] bg-[#42A77A]/12"
                      : "text-[#C45D62] bg-[#C45D62]/12"
                  }`}>
                    {idx.isPositive ? <ArrowUpRight className="h-2.5 w-2.5 inline" /> : <ArrowDownRight className="h-2.5 w-2.5 inline" />}
                    {idx.isPositive ? "+" : ""}{idx.pts.toFixed(1)} ({idx.isPositive ? "+" : ""}{idx.pct.toFixed(2)}%)
                  </span>
                ) : (
                  <span className="text-[10px] font-semibold text-[#68716C] tabular-nums">--</span>
                )}
              </div>
            );
          })}
        </div>

        {/* ================================================================= */}
        {/* RIGHT: GNN RISK SCORE, IST CLOCK, CMD+K, INSTITUTIONAL ACCOUNT     */}
        {/* ================================================================= */}
        <div className="flex items-center space-x-2 md:space-x-2.5 text-xs shrink-0">
          
          {/* Real-time Systemic GNN Contagion Risk Score Meter */}
          <div 
            className="hidden items-center space-x-2 rounded-[3px] border border-white/[0.065] bg-[#111614] px-2.5 py-1 text-xs 2xl:flex"
            title={`Overall market risk scored daily from how stocks move together (Last updated: ${gnnRisk.daily_date || 'Daily EOD'})`}
          >
            {gnnRisk.overall_system_risk < 0.35 ? (
              <ShieldCheck className="h-3.5 w-3.5 text-[#159570] shrink-0" />
            ) : (
              <ShieldAlert className="h-3.5 w-3.5 text-[#C45D62] shrink-0" />
            )}
            <div className="flex items-center space-x-1.5">
              <span className="text-[10px] font-mono text-[#68716C] uppercase font-medium">MARKET RISK</span>
              <span className="font-mono text-xs font-semibold text-[#C8A96B] tabular-nums">
                {Number(gnnRisk.overall_system_risk || 0).toFixed(2)}
              </span>
              <span className={`text-[9px] font-mono font-medium px-1.5 py-0.2 rounded-[2px] ${
                gnnRisk.overall_system_risk < 0.35 
                  ? "bg-[#159570]/15 text-[#42A77A] border border-[#159570]/30" 
                  : gnnRisk.overall_system_risk < 0.55 
                  ? "bg-[#B89655]/15 text-[#B89655] border border-[#B89655]/30" 
                  : "bg-[#C45D62]/15 text-[#C45D62] border border-[#C45D62]/30"
              }`}>
                {gnnRisk.contagion_status || (gnnRisk.overall_system_risk < 0.35 ? "LOW" : "ELEVATED")}
              </span>
            </div>
          </div>

          {/* Feed & WebSocket Status Pill */}
          <div className="flex items-center space-x-1.5 bg-[#111614] border border-white/[0.065] rounded-md px-2.5 py-1 text-[11px] font-mono transition-all duration-200">
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                isSimulatedFeed
                  ? "bg-[#B89655]"
                  : connectionStatus === "CONNECTED"
                  ? "bg-[#159570]"
                  : "bg-[#B89655]"
              }`}
            />
            <span className="text-[#A7ADA8] hidden sm:inline transition-colors duration-200">
              {isSimulatedFeed
                ? "CACHED PRICES"
                : connectionStatus === "CONNECTED"
                ? "LIVE FEED"
                : connectionStatus}
            </span>
          </div>

          {/* Global Cmd+K Search Trigger */}
          <button
            onClick={() => setIsPaletteOpen(true)}
            className="flex h-10 w-10 items-center justify-center rounded-[3px] border border-white/[0.065] bg-[#111614] text-xs text-[#A7ADA8] transition-all hover:border-white/[0.12] hover:bg-[#1B2420] hover:text-[#F2F0E8] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#159570] md:w-auto md:space-x-1.5 md:px-2 md:py-1"
            title="Search anything (Ctrl+K)"
          >
            <Search className="h-3 w-3 text-[#68716C]" />
            <kbd className="hidden rounded-[2px] border border-white/[0.065] bg-[#161C19] px-1 py-0.2 font-mono text-[9px] text-[#A7ADA8] md:inline">
              ⌘K
            </kbd>
          </button>

          {/* Institutional Account Switcher */}
          <div className="flex items-center space-x-1">
            <button
              onClick={() => setIsCustomerLoginModalOpen(true)}
              className="flex h-10 items-center space-x-2 rounded-[3px] border border-white/[0.08] bg-[#111614] px-2 transition-all hover:border-[#159570]/50 hover:bg-[#1B2420] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#159570] sm:px-2.5 sm:py-1"
              title="Your account and portfolio"
            >
              <div className="h-5 w-5 rounded-full bg-[#159570]/20 border border-[#159570]/40 flex items-center justify-center text-[10px] font-bold text-[#159570]">
                {currentCustomer ? currentCustomer.name.charAt(0) : <User className="h-3 w-3" />}
              </div>
              <div className="hidden flex-col text-left sm:flex">
                <div className="flex items-center space-x-1">
                  <span className="font-medium text-[11px] text-[#F2F0E8] truncate max-w-[90px] sm:max-w-[120px]">
                    {currentCustomer ? currentCustomer.name : "Personal Portfolio"}
                  </span>
                  <span className="text-[8px] font-mono px-1 py-0.1 rounded-[2px] bg-[#C8A96B]/15 text-[#C8A96B] border border-[#C8A96B]/30">
                    {currentCustomer ? (currentCustomer.account_tier === "PRO_QUANT" ? "PRO" : currentCustomer.account_tier.split("_")[0]) : "LOCAL"}
                  </span>
                </div>
                <span className="text-[9px] font-mono text-[#68716C] flex items-center gap-1">
                  <span className={`h-1 w-1 rounded-full ${currentCustomer ? "bg-[#159570]" : "bg-[#68716C]"}`} />
                  <span>{currentCustomer ? "Live P&L" : "Local portfolio"}</span>
                </span>
              </div>
            </button>

            {currentCustomer && (
              <button
                onClick={() => refreshCustomerPortfolioLive()}
                disabled={isLiveSyncing}
                className="p-1.5 bg-[#111614] hover:bg-[#1B2420] border border-white/[0.065] text-[#A7ADA8] hover:text-[#159570] rounded-[3px] transition-colors"
                title="Fetch latest live market quotes from Yahoo Finance"
              >
                <RefreshCw className={`h-3 w-3 ${isLiveSyncing ? "animate-spin text-[#159570]" : ""}`} />
              </button>
            )}
          </div>

        </div>
      </header>

      {/* Global Command Palette Dialog */}
      <CommandPalette isOpen={isPaletteOpen} onClose={() => setIsPaletteOpen(false)} />

      {/* Customer Portfolio Login & Account Switcher Modal */}
      <CustomerLoginModal />
    </>
  );
};
