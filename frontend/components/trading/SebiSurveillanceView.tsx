"use client";

import React, { useState, useMemo, useEffect, useCallback } from "react";
import {
  ShieldAlert,
  AlertTriangle,
  Search,
  Activity,
  FileText,
  RefreshCw,
  Loader2
} from "lucide-react";
import { getApiBaseUrl } from "../../lib/api";

interface SurveillanceItem {
  symbol: string;
  name?: string | null;
  framework: string;
  stage: string;
  stage_label: string;
  detail?: string | null;
}

interface SurveillanceCounts {
  asm: number;
  gsm: number;
  fo_ban: number;
  total: number;
}

interface SurveillanceResponse {
  as_of: string;
  feed_available: boolean;
  reason?: string | null;
  sources?: Record<string, string>;
  fo_ban_date?: string | null;
  asm: SurveillanceItem[];
  gsm: SurveillanceItem[];
  fo_ban: SurveillanceItem[];
  counts: SurveillanceCounts;
}

interface SebiPolicyItem {
  circular_no: string;
  title: string;
  issuing_authority?: string;
  category?: string;
  issue_date?: string;
  effective_date?: string;
  impact_level?: string;
  summary?: string;
  regulatory_implication?: string;
}

const formatDate = (raw?: string | null): string => {
  if (!raw) return "--";
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  return parsed.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
};

export const SebiSurveillanceView: React.FC = () => {
  const [searchTerm, setSearchTerm] = useState("");
  const [stageFilter, setStageFilter] = useState<string>("ALL");
  const [surveillance, setSurveillance] = useState<SurveillanceResponse | null>(null);
  const [policies, setPolicies] = useState<SebiPolicyItem[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [isSyncing, setIsSyncing] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [refreshNonce, setRefreshNonce] = useState<number>(0);

  const loadPolicies = useCallback(async (): Promise<void> => {
    const res = await fetch(`${getApiBaseUrl()}/api/v1/fno/sebi-policies`, { cache: "no-store" });
    if (!res.ok) throw new Error(`Circular feed returned HTTP ${res.status}`);
    const data = await res.json();
    setPolicies(Array.isArray(data) ? data : []);
  }, []);

  const loadSurveillance = useCallback(async (): Promise<void> => {
    const res = await fetch(`${getApiBaseUrl()}/api/v1/nse/surveillance`, { cache: "no-store" });
    if (!res.ok) throw new Error(`Surveillance feed returned HTTP ${res.status}`);
    const data: SurveillanceResponse = await res.json();
    setSurveillance(data);
  }, []);

  const loadAll = useCallback(async (): Promise<void> => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const results = await Promise.allSettled([loadSurveillance(), loadPolicies()]);
      const failures = results.filter((r): r is PromiseRejectedResult => r.status === "rejected");
      if (failures.length === results.length) {
        setErrorMessage(failures.map((f) => String(f.reason?.message || f.reason)).join("; "));
      } else if (failures.length > 0) {
        setErrorMessage(failures.map((f) => String(f.reason?.message || f.reason)).join("; "));
      }
    } finally {
      setIsLoading(false);
    }
  }, [loadSurveillance, loadPolicies]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshNonce]);

  const allScrips = useMemo<SurveillanceItem[]>(() => {
    if (!surveillance) return [];
    return [...(surveillance.asm || []), ...(surveillance.gsm || []), ...(surveillance.fo_ban || [])];
  }, [surveillance]);

  const filteredScrips = useMemo(() => {
    return allScrips.filter((item) => {
      const term = searchTerm.trim().toLowerCase();
      const matchesSearch =
        term.length === 0 ||
        item.symbol.toLowerCase().includes(term) ||
        (item.name || "").toLowerCase().includes(term) ||
        (item.stage_label || "").toLowerCase().includes(term);
      const matchesStage =
        stageFilter === "ALL" || String(item.framework || "").toUpperCase() === stageFilter;
      return matchesSearch && matchesStage;
    });
  }, [allScrips, searchTerm, stageFilter]);

  const counts: SurveillanceCounts = surveillance?.counts || { asm: 0, gsm: 0, fo_ban: 0, total: 0 };
  const feedAvailable = Boolean(surveillance?.feed_available);
  const feedUnavailableReason =
    surveillance?.reason || (!surveillance ? "Surveillance feed has not responded yet." : "Exchange surveillance feed returned no data.");

  const handleSyncRss = async (): Promise<void> => {
    setIsSyncing(true);
    setSyncMessage(null);
    setErrorMessage(null);
    try {
      const res = await fetch(`${getApiBaseUrl()}/api/v1/fno/ai-scan/sync-news`, {
        method: "POST",
        cache: "no-store"
      });
      if (!res.ok) throw new Error(`RSS sync returned HTTP ${res.status}`);
      const status = await res.json();
      setSyncMessage(
        `Sync complete: ${Number(status?.total_sebi_circulars ?? 0)} SEBI circulars cached, ${Number(status?.total_news_cached ?? 0)} news items cached.`
      );
      await loadPolicies();
    } catch (err: any) {
      setErrorMessage(`Live RSS sync failed: ${err?.message || "unknown error"}`);
    } finally {
      setIsSyncing(false);
    }
  };

  return (
    <div className="space-y-5 text-[#F2F0E8] font-sans pb-16">
      {/* HEADER SECTION */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-white/[0.065] pb-4">
        <div>
          <div className="text-[10px] font-mono text-[#C8A96B] font-semibold tracking-wider uppercase mb-1 flex items-center gap-1.5">
            <ShieldAlert className="h-3.5 w-3.5" />
            <span>REGULATORY ALERTS</span>
          </div>
          <h2 className="text-xl md:text-2xl font-bold font-sans tracking-tight text-[#F2F0E8]">
            SEBI REGULATORY ALERTS
          </h2>
          <p className="text-xs text-[#A7ADA8] mt-0.5">
            Live exchange surveillance lists (Additional Surveillance Measures, Graded Surveillance Measures and F&amp;O ban) plus official SEBI circulars.
          </p>
        </div>

        <div className="flex items-center flex-wrap gap-2 text-xs font-mono">
          <div className="bg-[#111614] border border-white/[0.065] rounded-[3px] px-3 py-1.5 flex items-center space-x-2">
            <Activity className="h-3.5 w-3.5 text-[#159570]" />
            <span className="text-[#A7ADA8]">FEED:</span>
            {isLoading ? (
              <span className="text-[#C8A96B] font-semibold">SYNCING</span>
            ) : feedAvailable ? (
              <span className="text-[#42A77A] font-semibold">LIVE</span>
            ) : (
              <span className="text-[#C45D62] font-semibold">UNAVAILABLE</span>
            )}
          </div>
          <button
            onClick={() => setRefreshNonce((n) => n + 1)}
            disabled={isLoading}
            className="flex items-center gap-1.5 bg-[#111614] border border-white/[0.065] rounded-[3px] px-3 py-1.5 text-[#A7ADA8] hover:text-[#F2F0E8] transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isLoading ? "animate-spin" : ""}`} />
            Refresh
          </button>
          <button
            onClick={handleSyncRss}
            disabled={isSyncing}
            className="flex items-center gap-1.5 bg-[#159570]/15 border border-[#159570]/35 rounded-[3px] px-3 py-1.5 text-[#42A77A] hover:bg-[#159570]/25 transition-colors disabled:opacity-50"
          >
            {isSyncing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FileText className="h-3.5 w-3.5" />}
            Sync Live RSS
          </button>
        </div>
      </div>

      {/* Error / Unavailable Banners */}
      {errorMessage && (
        <div className="flex items-start gap-2 bg-[#C45D62]/10 border border-[#C45D62]/30 rounded-[3px] p-3 text-xs text-[#F2F0E8]">
          <AlertTriangle className="h-4 w-4 text-[#C45D62] shrink-0 mt-0.5" />
          <div>
            <div className="font-semibold text-[#C45D62] uppercase tracking-wider text-[10px]">Feed issue</div>
            <div className="text-[#D8DCDA] leading-relaxed mt-0.5">{errorMessage}</div>
          </div>
        </div>
      )}

      {syncMessage && (
        <div className="bg-[#159570]/10 border border-[#159570]/30 rounded-[3px] p-3 text-xs text-[#42A77A]">
          {syncMessage}
        </div>
      )}

      {surveillance && !feedAvailable && (
        <div className="flex items-start gap-2 bg-[#C8A96B]/10 border border-[#C8A96B]/30 rounded-[3px] p-3 text-xs text-[#F2F0E8]">
          <AlertTriangle className="h-4 w-4 text-[#C8A96B] shrink-0 mt-0.5" />
          <div>
            <div className="font-semibold text-[#C8A96B] uppercase tracking-wider text-[10px]">Exchange surveillance feeds unavailable</div>
            <div className="text-[#D8DCDA] leading-relaxed mt-0.5">{feedUnavailableReason}</div>
            <div className="text-[10px] text-[#68716C] mt-1 font-mono">
              No watchlist rows are shown rather than displaying stale or reference data.
            </div>
          </div>
        </div>
      )}

      {/* METRIC SCORECARDS (dynamic from live response) */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <div className="bg-[#111614] border border-white/[0.065] rounded-[3px] p-3.5 space-y-1 specular-border font-mono">
          <div className="text-[10px] text-[#A7ADA8] uppercase font-sans font-medium">ASM watch (extra margin)</div>
          <div className="text-xl font-bold text-[#F2F0E8] tabular-nums">{feedAvailable ? counts.asm : "--"}</div>
          <div className="text-[10px] text-[#C8A96B]">Additional Surveillance Measure</div>
        </div>

        <div className="bg-[#111614] border border-white/[0.065] rounded-[3px] p-3.5 space-y-1 specular-border font-mono">
          <div className="text-[10px] text-[#A7ADA8] uppercase font-sans font-medium">GSM watch (micro-caps)</div>
          <div className="text-xl font-bold text-[#F2F0E8] tabular-nums">{feedAvailable ? counts.gsm : "--"}</div>
          <div className="text-[10px] text-[#68716C]">Graded Surveillance Measure</div>
        </div>

        <div className="bg-[#111614] border border-white/[0.065] rounded-[3px] p-3.5 space-y-1 specular-border font-mono">
          <div className="text-[10px] text-[#A7ADA8] uppercase font-sans font-medium">F&amp;O ban list</div>
          <div className="text-xl font-bold text-[#C45D62] tabular-nums">{feedAvailable ? counts.fo_ban : "--"}</div>
          <div className="text-[10px] text-[#C45D62]">No new F&amp;O positions</div>
        </div>

        <div className="bg-[#111614] border border-white/[0.065] rounded-[3px] p-3.5 space-y-1 specular-border font-mono">
          <div className="text-[10px] text-[#A7ADA8] uppercase font-sans font-medium">Total surveillance list</div>
          <div className="text-xl font-bold text-[#C8A96B] tabular-nums">{feedAvailable ? counts.total : "--"}</div>
          <div className="text-[10px] text-[#A7ADA8]">
            {surveillance?.fo_ban_date ? `F&O ban date: ${surveillance.fo_ban_date}` : "Live NSE lists"}
          </div>
        </div>
      </div>

      {/* MAIN DATA TABLE & FILTER CONTROLS */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-[3px] p-4 space-y-3.5 specular-border">
        {/* Filter Bar */}
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-2 border-b border-white/[0.065]">
          <div className="flex items-center space-x-2">
            <div className="relative">
              <Search className="h-3.5 w-3.5 text-[#68716C] absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                placeholder="Search symbol or name..."
                className="bg-[#0C100F] border border-white/[0.08] rounded-[3px] pl-8 pr-3 py-1 text-xs text-[#F2F0E8] placeholder-[#68716C] outline-none focus:border-[#159570]/50 w-56"
              />
            </div>

            <select
              value={stageFilter}
              onChange={(e) => setStageFilter(e.target.value)}
              className="bg-[#0C100F] border border-white/[0.08] rounded-[3px] px-2.5 py-1 text-xs text-[#F2F0E8] outline-none cursor-pointer"
            >
              <option value="ALL">All Frameworks</option>
              <option value="ASM">ASM</option>
              <option value="GSM">GSM</option>
              <option value="FNO_BAN">F&amp;O Ban</option>
            </select>
          </div>

          <div className="text-[11px] font-mono text-[#68716C]">
            Showing {filteredScrips.length} of {allScrips.length} securities
            {surveillance?.as_of ? ` · As of ${formatDate(surveillance.as_of)}` : ""}
          </div>
        </div>

        {/* Tabular Grid */}
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs font-sans">
            <thead>
              <tr className="border-b border-white/[0.065] text-[10px] text-[#A7ADA8] font-mono uppercase">
                <th className="py-2 px-3">Symbol</th>
                <th className="py-2 px-3">Security Name</th>
                <th className="py-2 px-3">Framework</th>
                <th className="py-2 px-3">Stage / List</th>
                <th className="py-2 px-3">Exchange Detail</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.04]">
              {!isLoading && filteredScrips.length === 0 && (
                <tr>
                  <td colSpan={5} className="py-6 text-center text-[11px] text-[#68716C]">
                    {feedAvailable
                      ? "No securities match the current filter."
                      : "Surveillance data is currently unavailable; no rows are displayed."}
                  </td>
                </tr>
              )}
              {filteredScrips.map((scrip) => {
                const framework = String(scrip.framework || "").toUpperCase();
                return (
                  <tr key={`${framework}-${scrip.symbol}`} className="hover:bg-[#161C19] transition-colors">
                    <td className="py-2.5 px-3 font-mono font-semibold text-[#F2F0E8]">{scrip.symbol}</td>
                    <td className="py-2.5 px-3 text-[#A7ADA8] text-[11px]">{scrip.name || "--"}</td>
                    <td className="py-2.5 px-3 font-mono text-[11px] text-[#A7ADA8]">{framework || "--"}</td>
                    <td className="py-2.5 px-3">
                      <span
                        className={`inline-flex items-center px-2 py-0.5 rounded-[2px] text-[10px] font-mono font-medium border ${
                          framework === "FNO_BAN" || framework === "GSM"
                            ? "bg-[#C45D62]/12 text-[#C45D62] border-[#C45D62]/30"
                            : "bg-[#C8A96B]/12 text-[#C8A96B] border-[#C8A96B]/30"
                        }`}
                      >
                        {scrip.stage_label || scrip.stage || "--"}
                      </span>
                    </td>
                    <td className="py-2.5 px-3 text-[11px] text-[#68716C] max-w-xs truncate" title={scrip.detail || ""}>
                      {scrip.detail || "--"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* REGULATORY CIRCULARS (live SEBI RSS via backend) */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-[3px] p-4 space-y-3 specular-border">
        <div className="flex items-center justify-between border-b border-white/[0.065] pb-2">
          <div className="flex items-center space-x-2">
            <FileText className="h-4 w-4 text-[#159570]" />
            <h3 className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
              RECENT SEBI &amp; EXCHANGE REGULATORY CIRCULARS
            </h3>
          </div>
          <span className="text-[10px] font-mono text-[#68716C]">{policies.length} circulars loaded</span>
        </div>

        {policies.length === 0 ? (
          <div className="text-[11px] text-[#68716C] bg-[#0C100F] border border-white/[0.04] rounded-[3px] p-3">
            {isLoading
              ? "Loading official SEBI circulars..."
              : "No circulars available. Use Sync Live RSS to pull the latest SEBI feed."}
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            {policies.slice(0, 9).map((cir) => (
              <div key={cir.circular_no} className="bg-[#0C100F] border border-white/[0.065] rounded-[3px] p-3 space-y-1.5 font-sans">
                <div className="flex items-center justify-between text-[10px] font-mono text-[#C8A96B]">
                  <span className="truncate pr-2">{cir.circular_no}</span>
                  <span className="text-[#68716C] shrink-0">{formatDate(cir.issue_date)}</span>
                </div>
                <div className="text-xs font-semibold text-[#F2F0E8] leading-tight">{cir.title}</div>
                {cir.issuing_authority && (
                  <div className="text-[10px] font-mono text-[#68716C]">
                    {cir.issuing_authority}
                    {cir.category ? ` · ${cir.category}` : ""}
                  </div>
                )}
                <p className="text-[11px] text-[#A7ADA8] leading-relaxed line-clamp-4">
                  {cir.summary || cir.regulatory_implication || "No summary provided in the SEBI feed."}
                </p>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
