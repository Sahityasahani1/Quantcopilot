"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  X,
  TrendingUp,
  TrendingDown,
  Building2,
  BarChart2,
  Activity,
  ArrowUpRight,
  ArrowDownRight,
  AlertTriangle,
  RefreshCw,
  Loader2
} from "lucide-react";
import { getApiBaseUrl } from "../../lib/api";

interface GrowwOverviewDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  symbol: string;
  currentPrice: number;
  onOpenOrderModal: (side: "BUY" | "SELL") => void;
}

interface NseOverviewFundamentals {
  company_name?: string | null;
  sector?: string | null;
  market_cap?: number | null;
  pe_ratio?: number | null;
  pb_ratio?: number | null;
  industry_pe?: number | null;
  debt_to_equity?: number | null;
  roe?: number | null;
  eps_ttm?: number | null;
  dividend_yield?: number | null;
  available: boolean;
  source?: string | null;
}

interface NseFiiDii {
  date?: string | null;
  fii_net?: number | null;
  dii_net?: number | null;
  available: boolean;
  source?: string | null;
  reason?: string | null;
}

interface NseOverviewResponse {
  symbol: string;
  exchange: string;
  company_name?: string | null;
  last_price?: number | null;
  prev_close?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  volume?: number | null;
  change?: number | null;
  change_pct?: number | null;
  fifty_two_week_high?: number | null;
  fifty_two_week_low?: number | null;
  lower_circuit?: number | null;
  upper_circuit?: number | null;
  circuit_band_pct?: number | null;
  pcr_ratio?: number | null;
  max_pain_strike?: number | null;
  latest_rsi?: number | null;
  rsi_status?: string | null;
  fundamentals: NseOverviewFundamentals;
  fii_dii: NseFiiDii;
  is_simulated: boolean;
  data_source: string;
  reason?: string | null;
  as_of: string;
}

const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

const fmtPrice = (v: number | null | undefined): string =>
  isNum(v) ? `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : "--";

const fmtNum = (v: number | null | undefined, digits = 2): string => (isNum(v) ? v.toFixed(digits) : "--");

const fmtPct = (v: number | null | undefined, signed = false): string => {
  if (!isNum(v)) return "--";
  return `${signed && v >= 0 ? "+" : ""}${v.toFixed(2)}%`;
};

const fmtVolume = (v: number | null | undefined): string => {
  if (!isNum(v)) return "--";
  if (v >= 1e7) return `${(v / 1e7).toFixed(2)} Cr shares`;
  if (v >= 1e5) return `${(v / 1e5).toFixed(2)} L shares`;
  return `${Math.round(v).toLocaleString("en-IN")} shares`;
};

const fmtMarketCapCr = (v: number | null | undefined): string => {
  if (!isNum(v)) return "--";
  const cr = v / 1e7;
  return `₹${cr.toLocaleString("en-IN", { maximumFractionDigits: 0 })} Cr`;
};

const fmtDateTime = (raw?: string | null): string => {
  if (!raw) return "--";
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return d.toLocaleString("en-IN", { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
};

const rsiBadgeClass = (status?: string | null): string => {
  const s = String(status || "").toUpperCase();
  if (s === "OVERBOUGHT" || s === "BEARISH") return "text-[#C45D62] bg-[#C45D62]/10 border-[#C45D62]/30";
  if (s === "OVERSOLD" || s === "BULLISH") return "text-[#42A77A] bg-[#42A77A]/10 border-[#159570]/30";
  return "text-[#C8A96B] bg-[#C8A96B]/10 border-[#C8A96B]/30";
};

export const GrowwOverviewDrawer: React.FC<GrowwOverviewDrawerProps> = ({
  isOpen,
  onClose,
  symbol,
  currentPrice,
  onOpenOrderModal
}) => {
  const [overview, setOverview] = useState<NseOverviewResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [retryNonce, setRetryNonce] = useState<number>(0);

  const cleanSym = symbol ? symbol.replace("-EQ", "").toUpperCase() : "";

  useEffect(() => {
    if (!isOpen || !cleanSym) return;
    const controller = new AbortController();
    setIsLoading(true);
    setErrorMessage(null);
    fetch(`${getApiBaseUrl()}/api/v1/nse/overview/${encodeURIComponent(cleanSym)}`, {
      signal: controller.signal,
      cache: "no-store"
    })
      .then(async (res) => {
        if (!res.ok) {
          let detail = `HTTP ${res.status}`;
          try {
            const body = await res.json();
            if (typeof body?.detail === "string") detail = `${detail}: ${body.detail}`;
          } catch {
            /* ignore parse error */
          }
          throw new Error(detail);
        }
        return res.json();
      })
      .then((data: NseOverviewResponse) => {
        if (controller.signal.aborted) return;
        setOverview(data);
      })
      .catch((err: any) => {
        if (err?.name === "AbortError" || controller.signal.aborted) return;
        setOverview(null);
        setErrorMessage(err?.message || "Live stock overview unavailable.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setIsLoading(false);
      });
    return () => controller.abort();
  }, [isOpen, cleanSym, retryNonce]);

  useEffect(() => {
    if (!isOpen) {
      setOverview(null);
      setErrorMessage(null);
    }
  }, [isOpen]);

  const handleRetry = useCallback(() => setRetryNonce((n) => n + 1), []);

  if (!isOpen) return null;

  const price = isNum(overview?.last_price) ? Number(overview?.last_price) : currentPrice > 0 ? currentPrice : null;
  const change = overview?.change ?? null;
  const changePct = overview?.change_pct ?? null;
  const changeIsPos = (change ?? 0) >= 0;

  const todayLow = overview?.low ?? null;
  const todayHigh = overview?.high ?? null;
  const fiftyTwoLow = overview?.fifty_two_week_low ?? null;
  const fiftyTwoHigh = overview?.fifty_two_week_high ?? null;

  const todayRangePct =
    price !== null && isNum(todayLow) && isNum(todayHigh) && todayHigh > todayLow
      ? Math.max(0, Math.min(100, ((price - todayLow) / (todayHigh - todayLow)) * 100))
      : null;
  const fiftyTwoRangePct =
    price !== null && isNum(fiftyTwoLow) && isNum(fiftyTwoHigh) && fiftyTwoHigh > fiftyTwoLow
      ? Math.max(0, Math.min(100, ((price - fiftyTwoLow) / (fiftyTwoHigh - fiftyTwoLow)) * 100))
      : null;

  const fundamentals = overview?.fundamentals;
  const fiiDii = overview?.fii_dii;
  const isSimulated = Boolean(overview?.is_simulated);
  const companyName = overview?.company_name || fundamentals?.company_name || "";
  const sector = fundamentals?.sector || "";
  const rsiStatus = overview?.rsi_status;

  return (
    <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex justify-end transition-opacity">
      <div className="bg-[#0C100F] border-l border-white/[0.08] w-full max-w-lg h-full shadow-2xl flex flex-col font-sans text-[#F2F0E8] overflow-y-auto">
        {/* Header */}
        <div className="p-4 border-b border-white/[0.08] flex items-center justify-between bg-[#111614]">
          <div className="flex items-center space-x-3">
            <div className="w-10 h-10 rounded bg-[#161C19] border border-white/[0.08] flex items-center justify-center font-bold text-[#159570] text-sm">
              {symbol.slice(0, 3)}
            </div>
            <div>
              <div className="flex items-center space-x-2">
                <h2 className="text-base font-semibold text-[#F2F0E8] uppercase">{symbol}</h2>
                <span className="text-[10px] bg-[#0C100F] text-[#A7ADA8] px-2 py-0.5 rounded border border-white/[0.06] font-mono">
                  {overview?.exchange || "NSE"}
                </span>
              </div>
              <p className="text-[11px] text-[#68716C]">
                {companyName ? `${companyName}${sector ? ` · ${sector}` : ""}` : "Live Fundamentals & Market Profile"}
              </p>
            </div>
          </div>
          <button onClick={onClose} className="p-1.5 rounded text-[#68716C] hover:text-[#F2F0E8] hover:bg-[#161C19] transition-colors">
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="p-5 space-y-6 flex-1 font-mono">
          {/* Truthfulness Badge & Error Banner */}
          {isSimulated && (
            <div
              role="status"
              className="flex items-center gap-2 bg-[#C8A96B]/10 border border-[#C8A96B]/35 rounded-[3px] px-3 py-2 text-[10px] font-semibold uppercase tracking-wider text-[#C8A96B]"
            >
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
              <span>SIMULATED / DELAYED REFERENCE — not a live executable quote</span>
            </div>
          )}

          {errorMessage && (
            <div className="flex items-start justify-between gap-3 bg-[#C45D62]/10 border border-[#C45D62]/30 rounded p-3 text-xs text-[#F2F0E8]">
              <div className="flex items-start gap-2">
                <AlertTriangle className="h-4 w-4 text-[#C45D62] shrink-0 mt-0.5" />
                <div>
                  <div className="font-semibold text-[#C45D62] uppercase tracking-wider text-[10px]">Live overview unavailable</div>
                  <div className="text-[#D8DCDA] leading-relaxed mt-0.5">{errorMessage}</div>
                </div>
              </div>
              <button
                onClick={handleRetry}
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded border border-[#C45D62]/40 text-[11px] font-semibold text-[#F2F0E8] hover:bg-[#C45D62]/20 shrink-0"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Retry
              </button>
            </div>
          )}

          {isLoading && !overview && !errorMessage && (
            <div className="flex items-center justify-center gap-2 bg-[#111614] border border-white/[0.06] rounded p-5 text-xs text-[#A7ADA8]">
              <Loader2 className="h-4 w-4 animate-spin text-[#159570]" />
              <span>Loading live quote, fundamentals and flow data...</span>
            </div>
          )}

          {/* Live Price Header */}
          <div className="flex items-baseline justify-between bg-[#111614] border border-white/[0.06] rounded p-4">
            <div>
              <span className="text-[10px] text-[#68716C] uppercase tracking-wider block font-sans">Live Last Traded Price</span>
              <div className="text-2xl font-bold text-[#F2F0E8] mt-0.5">{fmtPrice(price)}</div>
              {overview?.prev_close != null && (
                <div className="text-[10px] text-[#68716C] mt-0.5">Prev close: {fmtPrice(overview.prev_close)}</div>
              )}
            </div>
            <div className="text-right">
              {change !== null || changePct !== null ? (
                <div className={`text-xs font-semibold flex items-center justify-end ${changeIsPos ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                  {changeIsPos ? <ArrowUpRight className="h-4 w-4 mr-0.5" /> : <ArrowDownRight className="h-4 w-4 mr-0.5" />}
                  {fmtPct(changePct, true)}
                  {isNum(change) ? ` (${changeIsPos ? "+" : ""}₹${change.toFixed(2)})` : ""}
                </div>
              ) : (
                <div className="text-xs font-semibold text-[#68716C]">--</div>
              )}
              <div className="text-[10px] text-[#68716C] mt-0.5">Volume: {fmtVolume(overview?.volume)}</div>
            </div>
          </div>

          {/* Performance Range Bars */}
          <div className="bg-[#111614] border border-white/[0.06] rounded p-4 space-y-5">
            <div className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-1.5 font-sans">
              <BarChart2 className="h-4 w-4 text-[#159570]" />
              PERFORMANCE RANGE
            </div>

            {/* Today's Low / High Range Bar */}
            <div className="space-y-1.5">
              <div className="flex justify-between text-xs">
                <div>
                  <span className="text-[10px] text-[#68716C] block">Today's Low</span>
                  <strong className="text-[#A7ADA8]">{fmtPrice(todayLow)}</strong>
                </div>
                <div className="text-right">
                  <span className="text-[10px] text-[#68716C] block">Today's High</span>
                  <strong className="text-[#A7ADA8]">{fmtPrice(todayHigh)}</strong>
                </div>
              </div>
              <div className="relative h-2 bg-[#161C19] rounded overflow-visible border border-white/[0.04]">
                {todayRangePct !== null ? (
                  <>
                    <div
                      className="absolute top-0 bottom-0 bg-gradient-to-r from-[#C45D62] via-[#B89655] to-[#42A77A] rounded opacity-75"
                      style={{ width: "100%" }}
                    />
                    <div
                      className="absolute -top-1 w-4 h-4 bg-[#F2F0E8] border-2 border-[#111614] rounded-full shadow-md transform -translate-x-1/2 transition-all duration-300"
                      style={{ left: `${todayRangePct}%` }}
                    />
                  </>
                ) : (
                  <div className="absolute inset-0 flex items-center justify-center text-[9px] text-[#68716C]">--</div>
                )}
              </div>
            </div>

            {/* 52-Week Low / High Range Bar */}
            <div className="space-y-1.5 pt-2 border-t border-white/[0.04]">
              <div className="flex justify-between text-xs">
                <div>
                  <span className="text-[10px] text-[#68716C] block">52-Week Low</span>
                  <strong className="text-[#A7ADA8]">{fmtPrice(fiftyTwoLow)}</strong>
                </div>
                <div className="text-right">
                  <span className="text-[10px] text-[#68716C] block">52-Week High</span>
                  <strong className="text-[#A7ADA8]">{fmtPrice(fiftyTwoHigh)}</strong>
                </div>
              </div>
              <div className="relative h-2 bg-[#161C19] rounded overflow-visible border border-white/[0.04]">
                {fiftyTwoRangePct !== null ? (
                  <>
                    <div
                      className="absolute top-0 bottom-0 bg-gradient-to-r from-[#C45D62] via-[#B89655] to-[#42A77A] rounded opacity-75"
                      style={{ width: "100%" }}
                    />
                    <div
                      className="absolute -top-1 w-4 h-4 bg-[#F2F0E8] border-2 border-[#111614] rounded-full shadow-md transform -translate-x-1/2 transition-all duration-300"
                      style={{ left: `${fiftyTwoRangePct}%` }}
                    />
                  </>
                ) : (
                  <div className="absolute inset-0 flex items-center justify-center text-[9px] text-[#68716C]">--</div>
                )}
              </div>
            </div>

            {/* Circuit Limits (derived from previous close by backend) */}
            <div className="grid grid-cols-2 gap-3 pt-2 border-t border-white/[0.04] text-xs">
              <div className="bg-[#0C100F] p-2.5 rounded border border-white/[0.04]">
                <span className="text-[10px] text-[#C45D62] font-semibold block">
                  Lower Circuit{isNum(overview?.circuit_band_pct) ? ` (${overview?.circuit_band_pct}%)` : ""}
                </span>
                <strong className="text-[#F2F0E8]">{fmtPrice(overview?.lower_circuit)}</strong>
              </div>
              <div className="bg-[#0C100F] p-2.5 rounded border border-white/[0.04]">
                <span className="text-[10px] text-[#42A77A] font-semibold block">
                  Upper Circuit{isNum(overview?.circuit_band_pct) ? ` (${overview?.circuit_band_pct}%)` : ""}
                </span>
                <strong className="text-[#F2F0E8]">{fmtPrice(overview?.upper_circuit)}</strong>
              </div>
            </div>
          </div>

          {/* Technical Sentiment & Market Indicators */}
          <div className="bg-[#111614] border border-white/[0.06] rounded p-4 space-y-3">
            <div className="flex justify-between items-center text-xs">
              <span className="font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-1.5 font-sans">
                <Activity className="h-4 w-4 text-[#159570]" />
                TECHNICAL SENTIMENT
              </span>
              <span className={`text-[10px] px-2 py-0.5 rounded border font-semibold font-mono ${rsiBadgeClass(rsiStatus)}`}>
                {rsiStatus ? String(rsiStatus).replace(/_/g, " ") : "--"}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2 text-center text-xs">
              <div className="bg-[#0C100F] p-2 rounded border border-white/[0.04]">
                <span className="text-[10px] text-[#68716C] block">PCR Ratio</span>
                <strong className="text-[#42A77A] text-sm">{fmtNum(overview?.pcr_ratio, 2)}</strong>
              </div>
              <div className="bg-[#0C100F] p-2 rounded border border-white/[0.04]">
                <span className="text-[10px] text-[#68716C] block">Max Pain</span>
                <strong className="text-[#F2F0E8] text-sm">{fmtPrice(overview?.max_pain_strike)}</strong>
              </div>
              <div className="bg-[#0C100F] p-2 rounded border border-white/[0.04]">
                <span className="text-[10px] text-[#68716C] block">RSI (14)</span>
                <strong className="text-[#42A77A] text-sm">{fmtNum(overview?.latest_rsi, 2)}</strong>
              </div>
            </div>
            {overview && (overview.pcr_ratio == null || overview.max_pain_strike == null) && (
              <div className="text-[10px] text-[#68716C] leading-relaxed">
                PCR / Max Pain are shown only when a live option chain with open interest is available.
              </div>
            )}
          </div>

          {/* Fundamental Ratios Grid */}
          <div className="bg-[#111614] border border-white/[0.06] rounded p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-1.5 font-sans">
                <Building2 className="h-4 w-4 text-[#159570]" />
                KEY FUNDAMENTALS
              </div>
              {fundamentals && !fundamentals.available && (
                <span className="text-[10px] text-[#68716C]">Unavailable from live source</span>
              )}
            </div>

            <div className="grid grid-cols-2 gap-3 text-xs">
              <div className="flex justify-between py-1.5 border-b border-white/[0.04]">
                <span className="text-[#68716C]">Market Cap</span>
                <strong className="text-[#F2F0E8]">{fmtMarketCapCr(fundamentals?.market_cap)}</strong>
              </div>
              <div className="flex justify-between py-1.5 border-b border-white/[0.04]">
                <span className="text-[#68716C]">P/E Ratio</span>
                <strong className="text-[#F2F0E8]">{fmtNum(fundamentals?.pe_ratio, 2)}</strong>
              </div>
              <div className="flex justify-between py-1.5 border-b border-white/[0.04]">
                <span className="text-[#68716C]">P/B Ratio</span>
                <strong className="text-[#F2F0E8]">{fmtNum(fundamentals?.pb_ratio, 2)}</strong>
              </div>
              <div className="flex justify-between py-1.5 border-b border-white/[0.04]">
                <span className="text-[#68716C]">Industry P/E</span>
                <strong className="text-[#F2F0E8]">{fmtNum(fundamentals?.industry_pe, 2)}</strong>
              </div>
              <div className="flex justify-between py-1.5 border-b border-white/[0.04]">
                <span className="text-[#68716C]">Debt to Equity</span>
                <strong className="text-[#F2F0E8]">{fmtNum(fundamentals?.debt_to_equity, 3)}</strong>
              </div>
              <div className="flex justify-between py-1.5 border-b border-white/[0.04]">
                <span className="text-[#68716C]">ROE</span>
                <strong className="text-[#42A77A]">{fundamentals?.roe != null ? `${fmtNum(fundamentals.roe, 2)}%` : "--"}</strong>
              </div>
              <div className="flex justify-between py-1.5 border-b border-white/[0.04]">
                <span className="text-[#68716C]">EPS (TTM)</span>
                <strong className="text-[#F2F0E8]">{fmtPrice(fundamentals?.eps_ttm)}</strong>
              </div>
              <div className="flex justify-between py-1.5 border-b border-white/[0.04]">
                <span className="text-[#68716C]">Div. Yield</span>
                <strong className="text-[#F2F0E8]">
                  {fundamentals?.dividend_yield != null ? `${fmtNum(fundamentals.dividend_yield, 2)}%` : "--"}
                </strong>
              </div>
            </div>
          </div>

          {/* Institutional Activity (FII / DII) */}
          <div className="bg-[#111614] border border-white/[0.06] rounded p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider block font-sans">
                Institutional Net Flow (Cash Market)
              </span>
              {fiiDii?.date && <span className="text-[10px] text-[#68716C]">{fiiDii.date}</span>}
            </div>
            {fiiDii?.available ? (
              <div className="grid grid-cols-2 gap-3 text-xs">
                <div className="bg-[#161C19] border border-white/[0.06] p-2.5 rounded flex items-center justify-between">
                  <span className="text-[#A7ADA8]">FII Net</span>
                  <strong className={`font-semibold ${(fiiDii.fii_net ?? 0) >= 0 ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                    {isNum(fiiDii.fii_net)
                      ? `${fiiDii.fii_net >= 0 ? "+" : "-"}₹${Math.abs(fiiDii.fii_net).toLocaleString("en-IN", { maximumFractionDigits: 0 })} Cr`
                      : "--"}
                  </strong>
                </div>
                <div className="bg-[#161C19] border border-white/[0.06] p-2.5 rounded flex items-center justify-between">
                  <span className="text-[#A7ADA8]">DII Net</span>
                  <strong className={`font-semibold ${(fiiDii.dii_net ?? 0) >= 0 ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                    {isNum(fiiDii.dii_net)
                      ? `${fiiDii.dii_net >= 0 ? "+" : "-"}₹${Math.abs(fiiDii.dii_net).toLocaleString("en-IN", { maximumFractionDigits: 0 })} Cr`
                      : "--"}
                  </strong>
                </div>
              </div>
            ) : (
              <div className="bg-[#0C100F] border border-white/[0.04] rounded p-2.5 text-[10px] text-[#A7ADA8] leading-relaxed">
                <span className="text-[#C8A96B] font-semibold uppercase tracking-wider block mb-0.5">FII / DII flow unavailable</span>
                {fiiDii?.reason || "Live NSE FII/DII feed and local cache are unavailable; no reference values are shown."}
                {fiiDii?.source ? ` (source: ${fiiDii.source})` : ""}
              </div>
            )}
          </div>

          {overview && (
            <div className="flex items-center justify-between text-[10px] text-[#68716C] border-t border-white/[0.04] pt-2">
              <span>Source: {overview.data_source || "--"}</span>
              <span>As of {fmtDateTime(overview.as_of)}</span>
            </div>
          )}
        </div>

        {/* Action Order Buttons */}
        <div className="p-4 border-t border-white/[0.08] bg-[#111614] flex space-x-3">
          <button
            onClick={() => { onClose(); onOpenOrderModal("BUY"); }}
            disabled={isSimulated}
            className="flex-1 bg-[#159570] hover:bg-[#0E6B50] disabled:opacity-40 disabled:cursor-not-allowed text-[#F2F0E8] font-semibold py-2.5 rounded text-xs uppercase tracking-wider flex items-center justify-center space-x-2 transition-colors"
          >
            <TrendingUp className="h-4 w-4" />
            <span>BUY {symbol}</span>
          </button>
          <button
            onClick={() => { onClose(); onOpenOrderModal("SELL"); }}
            disabled={isSimulated}
            className="flex-1 bg-[#C45D62] hover:bg-[#A84B50] disabled:opacity-40 disabled:cursor-not-allowed text-[#F2F0E8] font-semibold py-2.5 rounded text-xs uppercase tracking-wider flex items-center justify-center space-x-2 transition-colors"
          >
            <TrendingDown className="h-4 w-4" />
            <span>SELL {symbol}</span>
          </button>
        </div>
      </div>
    </div>
  );
};
