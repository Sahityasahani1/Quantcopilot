"use client";

import React, { useEffect, useState } from "react";
import {
  Settings,
  ShieldCheck,
  Cpu,
  Radio,
  Save,
  CheckCircle2,
  Server,
  ShieldAlert,
  AlertTriangle,
  Loader2,
  X,
} from "lucide-react";
import { getApiBaseUrl, getWsBaseUrl } from "../lib/api";
import {
  ApiError,
  getRiskSettings,
  triggerKillSwitch,
  updateRiskSettings,
  type KillSwitchResult,
  type RiskSettings,
} from "../lib/oms";

type GnnSensitivity = RiskSettings["gnn_sensitivity"];

function describeError(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return "Request failed.";
}

export const WorkstationSettingsView: React.FC = () => {
  const [varThreshold, setVarThreshold] = useState<number>(2.5);
  const [gnnSensitivity, setGnnSensitivity] = useState<GnnSensitivity>("BALANCED");
  const [drawdownAlert, setDrawdownAlert] = useState<number>(5.0);
  const [maxOrderNotional, setMaxOrderNotional] = useState<number>(5_000_000);
  const [maxOpenPositions, setMaxOpenPositions] = useState<number>(25);
  const [forecastHorizon, setForecastHorizon] = useState<number>(14);
  const [finbertThreshold, setFinbertThreshold] = useState<number>(0.15);
  const [newsPollingInterval] = useState<number>(15);
  const [autoHedgeEnabled, setAutoHedgeEnabled] = useState<boolean>(true);
  const [tradingHalted, setTradingHalted] = useState<boolean>(false);

  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [isSaved, setIsSaved] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [showKillConfirm, setShowKillConfirm] = useState<boolean>(false);
  const [killBusy, setKillBusy] = useState<boolean>(false);
  const [killResult, setKillResult] = useState<KillSwitchResult | null>(null);

  const applyRisk = (risk: RiskSettings) => {
    setVarThreshold(risk.max_var_pct);
    setGnnSensitivity(risk.gnn_sensitivity);
    setDrawdownAlert(risk.daily_drawdown_limit_pct);
    setMaxOrderNotional(risk.max_order_notional);
    setMaxOpenPositions(risk.max_open_positions);
    setAutoHedgeEnabled(risk.auto_hedge_enabled);
    setTradingHalted(risk.trading_halted);
  };

  const loadRisk = async () => {
    setIsLoading(true);
    try {
      applyRisk(await getRiskSettings());
      setError(null);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    loadRisk();
  }, []);

  const handleSave = async () => {
    setIsSaving(true);
    setError(null);
    try {
      const risk = await updateRiskSettings({
        max_var_pct: varThreshold,
        gnn_sensitivity: gnnSensitivity,
        daily_drawdown_limit_pct: drawdownAlert,
        max_order_notional: maxOrderNotional,
        max_open_positions: maxOpenPositions,
        auto_hedge_enabled: autoHedgeEnabled,
      });
      applyRisk(risk);
      setIsSaved(true);
      setTimeout(() => setIsSaved(false), 3000);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setIsSaving(false);
    }
  };

  const handleKillSwitch = async () => {
    setKillBusy(true);
    setError(null);
    try {
      const result = await triggerKillSwitch();
      setKillResult(result);
      setTradingHalted(true);
      setShowKillConfirm(false);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setKillBusy(false);
    }
  };

  return (
    <div className="space-y-6 max-w-5xl mx-auto font-sans select-none text-[#F2F0E8]">
      {/* Header */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 shadow-sm flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="space-y-1">
          <div className="flex items-center space-x-2.5">
            <div className="h-6 w-6 rounded-sm bg-[#0C100F] border border-white/[0.065] flex items-center justify-center text-[#159570]">
              <Settings className="h-3.5 w-3.5" />
            </div>
            <span className="text-[10px] font-mono text-[#159570] font-semibold tracking-wider uppercase">
              SYSTEM &amp; CONFIGURATION
            </span>
          </div>
          <h2 className="text-xl font-bold tracking-tight text-[#F2F0E8] uppercase font-sans">
            WORKSTATION SETTINGS &amp; SYSTEM PREFERENCES
          </h2>
          <p className="text-xs text-[#A7ADA8] font-sans">
            Account risk limits are persisted through the OMS/RMS API. AI/NLP display preferences are session-local.
          </p>
        </div>

        <div className="flex items-center space-x-2">
          <button
            onClick={() => setShowKillConfirm(true)}
            disabled={tradingHalted}
            className="flex items-center space-x-2 bg-[#C45D62] hover:bg-[#A84B50] disabled:opacity-50 disabled:cursor-not-allowed text-white font-medium px-3.5 py-2 rounded-sm text-xs font-sans transition-colors shadow-sm"
          >
            <ShieldAlert className="h-3.5 w-3.5" />
            <span>{tradingHalted ? "Trading Halted" : "Emergency Kill Switch"}</span>
          </button>
          <button
            onClick={handleSave}
            disabled={isSaving || isLoading}
            className="flex items-center space-x-2 bg-[#159570] hover:bg-[#0E6B50] disabled:opacity-60 text-[#F2F0E8] font-medium px-3.5 py-2 rounded-sm text-xs font-sans transition-colors shadow-sm"
          >
            {isSaving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            <span>{isSaved ? "Saved Successfully" : isSaving ? "Saving…" : "Save Risk Limits"}</span>
          </button>
        </div>
      </div>

      {tradingHalted && (
        <div className="bg-[#C45D62]/10 border border-[#C45D62]/30 rounded-sm p-3 text-xs text-[#E8A0A4] flex items-start space-x-2 font-sans">
          <ShieldAlert className="mt-0.5 h-4 w-4 flex-shrink-0 text-[#C45D62]" />
          <span>
            Trading is halted for this account. Every new risk-increasing order is rejected by the pre-trade RMS.
            {killResult ? ` ${killResult.cancelled_orders} open order(s) cancelled in ${killResult.elapsed_ms.toFixed(2)} ms.` : ""}
          </span>
        </div>
      )}

      {error && (
        <div className="bg-[#C45D62]/10 border border-[#C45D62]/30 rounded-sm p-3 text-xs text-[#E8A0A4] flex items-start space-x-2 font-sans">
          <AlertTriangle className="mt-0.5 h-4 w-4 flex-shrink-0 text-[#C45D62]" />
          <span>{error}</span>
        </div>
      )}

      {isSaved && (
        <div className="bg-[#159570]/10 border border-[#159570]/30 rounded-sm p-3 text-xs text-[#42A77A] flex items-center space-x-2 font-sans">
          <CheckCircle2 className="h-4 w-4 text-[#42A77A]" />
          <span>Account risk limits saved and enforced by the OMS/RMS.</span>
        </div>
      )}

      {isLoading && (
        <div className="text-xs font-mono text-[#A7ADA8] flex items-center space-x-2">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          <span>Loading account risk settings…</span>
        </div>
      )}

      {/* Settings Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
        {/* Section 1: Quantitative Risk Tolerances */}
        <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 shadow-sm space-y-4">
          <div className="flex items-center space-x-2 border-b border-white/[0.065] pb-3">
            <ShieldCheck className="h-4 w-4 text-[#159570]" />
            <h3 className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider font-sans">
              Portfolio Risk &amp; GNN Limits
            </h3>
          </div>

          <div className="space-y-3.5 text-xs">
            <div>
              <div className="flex justify-between mb-1.5 font-sans">
                <span className="text-[#A7ADA8] font-medium">Max 99% VaR Limit (% of Portfolio):</span>
                <span className="text-[#F2F0E8] font-mono font-bold tabular-nums">{varThreshold}%</span>
              </div>
              <input
                type="range"
                min="1.0"
                max="6.0"
                step="0.5"
                value={varThreshold}
                disabled={isLoading}
                onChange={(e) => setVarThreshold(parseFloat(e.target.value))}
                className="w-full accent-[#159570] cursor-pointer bg-[#0C100F]"
              />
            </div>

            <div>
              <label className="text-[#A7ADA8] font-medium block mb-1.5 font-sans">
                GNN Contagion Vector Sensitivity:
              </label>
              <select
                value={gnnSensitivity}
                disabled={isLoading}
                onChange={(e) => setGnnSensitivity(e.target.value as GnnSensitivity)}
                className="w-full bg-[#0C100F] border border-white/[0.065] rounded-sm p-2 text-[#F2F0E8] focus:outline-none focus:border-[#159570] font-sans text-xs"
              >
                <option value="AGGRESSIVE" className="bg-[#161C19]">Permissive (Aggressive capital usage)</option>
                <option value="BALANCED" className="bg-[#161C19]">Balanced (Standard NSE beta tracking)</option>
                <option value="CONSERVATIVE" className="bg-[#161C19]">Strict (Zero-tolerance contagion shocks)</option>
              </select>
            </div>

            <div>
              <div className="flex justify-between mb-1.5 font-sans">
                <span className="text-[#A7ADA8] font-medium">Daily Drawdown Alert Threshold:</span>
                <span className="text-[#C45D62] font-mono font-bold tabular-nums">{drawdownAlert}%</span>
              </div>
              <input
                type="range"
                min="2.0"
                max="10.0"
                step="1.0"
                value={drawdownAlert}
                disabled={isLoading}
                onChange={(e) => setDrawdownAlert(parseFloat(e.target.value))}
                className="w-full accent-[#C45D62] cursor-pointer bg-[#0C100F]"
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <label className="block">
                <span className="text-[#A7ADA8] font-medium block mb-1.5 font-sans">Max Order Notional (₹):</span>
                <input
                  type="number"
                  min={1000}
                  step={50000}
                  value={maxOrderNotional}
                  disabled={isLoading}
                  onChange={(e) => setMaxOrderNotional(Math.max(1000, Number(e.target.value)))}
                  className="w-full bg-[#0C100F] border border-white/[0.065] rounded-sm p-2 text-[#F2F0E8] font-mono text-xs focus:outline-none focus:border-[#159570]"
                />
              </label>
              <label className="block">
                <span className="text-[#A7ADA8] font-medium block mb-1.5 font-sans">Max Open Positions:</span>
                <input
                  type="number"
                  min={1}
                  max={200}
                  value={maxOpenPositions}
                  disabled={isLoading}
                  onChange={(e) => setMaxOpenPositions(Math.max(1, Number(e.target.value)))}
                  className="w-full bg-[#0C100F] border border-white/[0.065] rounded-sm p-2 text-[#F2F0E8] font-mono text-xs focus:outline-none focus:border-[#159570]"
                />
              </label>
            </div>

            <div className="flex items-center justify-between pt-2 border-t border-white/[0.065]">
              <span className="text-[#A7ADA8] font-medium font-sans">Auto-Hedge via Index Put Options:</span>
              <button
                onClick={() => setAutoHedgeEnabled(!autoHedgeEnabled)}
                disabled={isLoading}
                className={`w-11 h-6 rounded-full transition-colors flex items-center px-0.5 ${autoHedgeEnabled ? "bg-[#159570]" : "bg-[#0C100F] border border-white/[0.065]"}`}
              >
                <div className={`w-5 h-5 rounded-full bg-[#F2F0E8] transition-transform ${autoHedgeEnabled ? "translate-x-5" : "translate-x-0"}`} />
              </button>
            </div>
          </div>
        </div>

        {/* Section 2: AI Deep Learning & NLP Parameters */}
        <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 shadow-sm space-y-4">
          <div className="flex items-center space-x-2 border-b border-white/[0.065] pb-3">
            <Cpu className="h-4 w-4 text-[#159570]" />
            <h3 className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider font-sans">
              AI Neural Predictor &amp; NLP
            </h3>
          </div>

          <div className="space-y-3.5 text-xs">
            <div>
              <label className="text-[#A7ADA8] font-medium block mb-1.5 font-sans">
                Default Forecast Horizon:
              </label>
              <select
                value={forecastHorizon}
                onChange={(e) => setForecastHorizon(parseInt(e.target.value))}
                className="w-full bg-[#0C100F] border border-white/[0.065] rounded-sm p-2 text-[#F2F0E8] focus:outline-none focus:border-[#159570] font-sans text-xs"
              >
                <option value={7} className="bg-[#161C19]">7 Days (Short-term momentum)</option>
                <option value={14} className="bg-[#161C19]">14 Days (Standard Quantile Forecast)</option>
                <option value={30} className="bg-[#161C19]">30 Days (Positional Drift)</option>
              </select>
            </div>

            <div>
              <div className="flex justify-between mb-1.5 font-sans">
                <span className="text-[#A7ADA8] font-medium">FinBERT Sentiment Polarity Cutoff:</span>
                <span className="text-[#42A77A] font-mono font-bold tabular-nums">&plusmn;{finbertThreshold}</span>
              </div>
              <input
                type="range"
                min="0.05"
                max="0.30"
                step="0.05"
                value={finbertThreshold}
                onChange={(e) => setFinbertThreshold(parseFloat(e.target.value))}
                className="w-full accent-[#159570] cursor-pointer bg-[#0C100F]"
              />
            </div>

            <div className="p-3 rounded-sm bg-[#0C100F] border border-white/[0.065] text-[11px] text-[#A7ADA8] space-y-1 font-sans">
              <span className="font-semibold text-[#F2F0E8] block">Spatio-Temporal Transformer Heads:</span>
              <p>56-feature alpha matrix &bull; CQR quantile envelope (&plusmn;80%/95%) &bull; trailing 260-bar lookback</p>
            </div>
          </div>
        </div>

        {/* Section 3: Data Ingestion & Live Feeds */}
        <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 shadow-sm space-y-4">
          <div className="flex items-center space-x-2 border-b border-white/[0.065] pb-3">
            <Radio className="h-4 w-4 text-[#159570]" />
            <h3 className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider font-sans">
              Live Feeds &amp; Regulatory Channels
            </h3>
          </div>

          <div className="space-y-3 text-xs">
            <div className="flex justify-between items-center font-sans">
              <span className="text-[#A7ADA8] font-medium">News &amp; Policy Polling Cadence:</span>
              <span className="text-[#F2F0E8] font-mono font-semibold tabular-nums">{newsPollingInterval} Minutes</span>
            </div>

            <div className="space-y-1.5 pt-1 font-sans">
              {[
                "Google News RSS (NSE Tickers)",
                "Moneycontrol Real-Time RSS",
                "Official SEBI Regulatory Feed (sebi.gov.in)",
                "Yahoo Finance NSE Direct API",
              ].map((source) => (
                <div
                  key={source}
                  className="flex items-center justify-between p-2 rounded-sm bg-[#0C100F] border border-white/[0.065]"
                >
                  <span className="text-[#F2F0E8] text-xs">{source}</span>
                  <span className="text-[10px] font-mono font-medium text-[#A7ADA8] bg-white/[0.04] border border-white/[0.08] px-2 py-0.5 rounded-sm">
                    CONFIGURED
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>

        {/* Section 4: System Architecture & Gateways */}
        <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 shadow-sm space-y-4">
          <div className="flex items-center space-x-2 border-b border-white/[0.065] pb-3">
            <Server className="h-4 w-4 text-[#159570]" />
            <h3 className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider font-sans">
              System Architecture &amp; Gateways
            </h3>
          </div>

          <div className="space-y-2 text-xs font-mono">
            <div className="flex justify-between items-center p-2 rounded-sm bg-[#0C100F] border border-white/[0.065]">
              <span className="text-[#A7ADA8] font-sans text-xs">REST API Gateway:</span>
              <span className="text-[#F2F0E8] font-mono truncate max-w-[200px]">{getApiBaseUrl()}</span>
            </div>

            <div className="flex justify-between items-center p-2 rounded-sm bg-[#0C100F] border border-white/[0.065]">
              <span className="text-[#A7ADA8] font-sans text-xs">WebSocket Endpoint:</span>
              <span className="text-[#F2F0E8] font-mono truncate max-w-[200px]">{getWsBaseUrl()}/ws</span>
            </div>

            <div className="flex justify-between items-center p-2 rounded-sm bg-[#0C100F] border border-white/[0.065]">
              <span className="text-[#A7ADA8] font-sans text-xs">Trading System Core:</span>
              <span className="text-[#F2F0E8] font-sans text-xs font-medium">FastAPI Async + Next.js 16</span>
            </div>

            <div className="flex justify-between items-center p-2 rounded-sm bg-[#0C100F] border border-white/[0.065]">
              <span className="text-[#A7ADA8] font-sans text-xs">Build Version:</span>
              <span className="text-[#A7ADA8] font-mono text-xs">v1.2.0-PRODUCTION</span>
            </div>
          </div>
        </div>
      </div>

      {/* Emergency Kill-Switch Confirmation */}
      {showKillConfirm && (
        <div className="fixed inset-0 z-[120] bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="w-full max-w-md rounded-md border border-[#C45D62]/40 bg-[#111614] p-6 shadow-2xl">
            <div className="flex items-start justify-between">
              <div className="flex items-center space-x-2 text-[#C45D62]">
                <ShieldAlert className="h-5 w-5" />
                <h3 className="text-sm font-semibold uppercase tracking-wider">Emergency Kill Switch</h3>
              </div>
              <button onClick={() => setShowKillConfirm(false)} className="text-[#A7ADA8] hover:text-[#F2F0E8]">
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="mt-3 text-xs text-[#A7ADA8] font-sans">
              This cancels every open order for this account and sets <span className="font-mono text-[#F2F0E8]">trading_halted = true</span>.
              New orders will be rejected until a risk administrator re-enables trading.
            </p>
            <div className="mt-5 flex items-center justify-end space-x-2">
              <button
                onClick={() => setShowKillConfirm(false)}
                className="rounded border border-white/[0.08] px-4 py-1.5 text-xs font-semibold text-[#F2F0E8] hover:bg-[#161C19]"
              >
                Cancel
              </button>
              <button
                onClick={handleKillSwitch}
                disabled={killBusy}
                className="flex items-center space-x-2 rounded bg-[#C45D62] px-4 py-1.5 text-xs font-semibold text-white hover:bg-[#A84B50] disabled:opacity-60"
              >
                {killBusy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                <span>{killBusy ? "Halting…" : "Engage Kill Switch"}</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
