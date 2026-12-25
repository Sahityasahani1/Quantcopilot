"use client";

import React, { useState, useEffect, useCallback, useMemo } from "react";
import { GoalSettings, PredictionPayload, PredictionScenarioPoint } from "../../types/trading";
import { getApiBaseUrl } from "../../lib/api";
import {
  Sparkles,
  X,
  ArrowRight,
  BarChart2,
  CheckCircle2,
  Lightbulb,
  AlertTriangle,
  RefreshCw,
  Loader2
} from "lucide-react";

interface GoalMatcherDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  symbol: string;
  currentPrice: number;
  prediction: PredictionPayload | null;
  onApplyPrediction: (payload: PredictionPayload) => void;
}

const DEFAULT_PROFIT_INR = 35000;
const DEFAULT_CAPITAL = 150000;
const DEFAULT_RETURN_PCT = 12.5;
const DEFAULT_HORIZON_DAYS = 14;
const MIN_HORIZON_DAYS = 1;
const MAX_HORIZON_DAYS = 20;
const DEBOUNCE_MS = 350;

const clampDays = (value: number): number => {
  const n = Number.isFinite(value) ? Math.round(value) : DEFAULT_HORIZON_DAYS;
  return Math.min(MAX_HORIZON_DAYS, Math.max(MIN_HORIZON_DAYS, n));
};

const stanceLabel = (score: number | null | undefined): string => {
  if (score === null || score === undefined || !Number.isFinite(score)) return "--";
  if (score >= 70) return "High";
  if (score >= 45) return "Moderate";
  return "Low";
};

interface GoalChartPath {
  goal: string;
  base: string;
  bull: string;
  bear: string;
  band: string;
}

const buildGoalChart = (points: PredictionScenarioPoint[]): GoalChartPath | null => {
  const valid = (points || []).filter((p) => p && Number.isFinite(Number(p.goalPathPrice)));
  if (valid.length < 2) return null;

  const values: number[] = [];
  valid.forEach((p) => {
    [p.goalPathPrice, p.basePrice, p.bullishPrice, p.bearishPrice, p.upperConfidence80, p.lowerConfidence80].forEach((v) => {
      const num = Number(v);
      if (Number.isFinite(num)) values.push(num);
    });
  });
  if (values.length === 0) return null;

  const minV = Math.min(...values);
  const maxV = Math.max(...values);
  const span = maxV - minV || 1;
  const padX = 8;
  const topY = 8;
  const bottomY = 112;
  const xAt = (i: number) => padX + (i / (valid.length - 1)) * (400 - padX * 2);
  const yAt = (v: number) => bottomY - ((Number(v) - minV) / span) * (bottomY - topY);

  const linePath = (key: "goalPathPrice" | "basePrice" | "bullishPrice" | "bearishPrice"): string =>
    valid
      .map((p, i) => `${i === 0 ? "M" : "L"} ${xAt(i).toFixed(1)} ${yAt(Number(p[key])).toFixed(1)}`)
      .join(" ");

  const upper = valid.map((p, i) => `${i === 0 ? "M" : "L"} ${xAt(i).toFixed(1)} ${yAt(Number(p.upperConfidence80)).toFixed(1)}`);
  const lower = valid
    .map((p, i) => ({ p, i }))
    .reverse()
    .map(({ p, i }) => `L ${xAt(i).toFixed(1)} ${yAt(Number(p.lowerConfidence80)).toFixed(1)}`);
  const band = [...upper, ...lower, "Z"].join(" ");

  return {
    goal: linePath("goalPathPrice"),
    base: linePath("basePrice"),
    bull: linePath("bullishPrice"),
    bear: linePath("bearishPrice"),
    band
  };
};

export const GoalMatcherDrawer: React.FC<GoalMatcherDrawerProps> = ({
  isOpen,
  onClose,
  symbol,
  currentPrice,
  prediction,
  onApplyPrediction
}) => {
  const [goalSettings, setGoalSettings] = useState<GoalSettings>({
    targetProfitAmount: DEFAULT_PROFIT_INR,
    targetReturnPct: DEFAULT_RETURN_PCT,
    targetPrice: currentPrice > 0 ? Number((currentPrice * 1.125).toFixed(2)) : 0,
    timeHorizonDays: DEFAULT_HORIZON_DAYS,
    capitalAllocated: DEFAULT_CAPITAL,
    riskTolerance: "MODERATE",
    goalType: "PROFIT_INR"
  });

  const [livePrediction, setLivePrediction] = useState<PredictionPayload | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [retryNonce, setRetryNonce] = useState<number>(0);

  const days = clampDays(goalSettings.timeHorizonDays);

  const targetProfit = useMemo(() => {
    const capital = Math.max(1, Number(goalSettings.capitalAllocated) || 0);
    if (goalSettings.goalType === "RETURN_PCT") {
      return (capital * (Number(goalSettings.targetReturnPct) || 0)) / 100;
    }
    if (goalSettings.goalType === "PRICE_TARGET") {
      if (!(currentPrice > 0)) return 0;
      const targetPx = Number(goalSettings.targetPrice) || 0;
      return ((targetPx - currentPrice) / currentPrice) * capital;
    }
    return Number(goalSettings.targetProfitAmount) || 0;
  }, [goalSettings, currentPrice]);

  const fetchPrediction = useCallback(
    async (signal: AbortSignal): Promise<void> => {
      if (!symbol) return;
      const capital = Math.max(1, Number(goalSettings.capitalAllocated) || 0);
      const query = new URLSearchParams({
        target_profit: String(Number(targetProfit.toFixed(2))),
        capital: String(capital),
        days: String(days),
        risk_profile: goalSettings.riskTolerance
      });
      const url = `${getApiBaseUrl()}/api/v1/fno/goal-prediction/${encodeURIComponent(symbol)}?${query.toString()}`;
      const res = await fetch(url, { signal, cache: "no-store" });
      if (!res.ok) {
        let detail = "";
        try {
          const errBody = await res.json();
          detail = typeof errBody?.detail === "string" ? errBody.detail : "";
        } catch {
          detail = "";
        }
        const err = new Error(detail || `Request failed with HTTP ${res.status}`) as Error & { status?: number };
        err.status = res.status;
        throw err;
      }
      const data = await res.json();

      const mapped: PredictionPayload = {
        symbol: String(data.symbol || symbol),
        currentPrice: Number(data.currentPrice),
        targetPrice: Number(data.targetPrice),
        expectedDate: String(data.expectedDate || `${days} Days`),
        feasibilityScore: Number(data.feasibilityScore),
        expectedReturnPct: Number(data.expectedReturnPct),
        recommendedPosition: data.recommendedPosition || "BUY_STOCK",
        recommendedEntry: Number(data.recommendedEntry),
        recommendedStopLoss: Number(data.recommendedStopLoss),
        recommendedTarget: Number(data.recommendedTarget),
        suggestedLotsOrQty: Number(data.suggestedLotsOrQty),
        trajectoryPoints: Array.isArray(data.trajectoryPoints)
          ? data.trajectoryPoints.map((pt: any) => ({
              timeOffset: Number(pt.timeOffset),
              timestamp: String(pt.timestamp ?? ""),
              basePrice: Number(pt.basePrice),
              bullishPrice: Number(pt.bullishPrice),
              bearishPrice: Number(pt.bearishPrice),
              goalPathPrice: Number(pt.goalPathPrice),
              upperConfidence95: Number(pt.upperConfidence95),
              lowerConfidence95: Number(pt.lowerConfidence95),
              upperConfidence80: Number(pt.upperConfidence80),
              lowerConfidence80: Number(pt.lowerConfidence80)
            }))
          : [],
        milestones: Array.isArray(data.milestones)
          ? data.milestones.map((m: any) => ({
              day: Number(m.day),
              price: Number(m.price),
              label: String(m.label ?? ""),
              achievedPct: Number(m.achievedPct)
            }))
          : [],
        appliedToChart: true,
        feasibilityDiagnosis: typeof data.feasibilityDiagnosis === "string" ? data.feasibilityDiagnosis : undefined,
        safetyChecklist: Array.isArray(data.safetyChecklist)
          ? data.safetyChecklist.map((item: any) => ({
              title: String(item.label ?? item.title ?? "Risk check"),
              detail: String(item.detail ?? ""),
              status: typeof item.status === "string" ? item.status : undefined
            }))
          : undefined,
        traderActionSummary: typeof data.traderActionSummary === "string" ? data.traderActionSummary : undefined
      };
      setLivePrediction(mapped);
      setErrorMessage(null);
    },
    [symbol, goalSettings.capitalAllocated, goalSettings.riskTolerance, targetProfit, days]
  );

  useEffect(() => {
    if (!isOpen || !symbol) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setIsLoading(true);
      fetchPrediction(controller.signal)
        .catch((err: any) => {
          if (err?.name === "AbortError") return;
          setLivePrediction(null);
          const status = err?.status;
          const prefix = status === 503 ? "Prediction data unavailable (HTTP 503)" : `Goal prediction failed${status ? ` (HTTP ${status})` : ""}`;
          setErrorMessage(`${prefix}: ${err?.message || "live market/model data could not be loaded"}`);
        })
        .finally(() => {
          if (!controller.signal.aborted) setIsLoading(false);
        });
    }, DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [isOpen, symbol, fetchPrediction, retryNonce]);

  useEffect(() => {
    if (!isOpen) {
      setErrorMessage(null);
      setLivePrediction(null);
    }
  }, [isOpen]);

  const chart = useMemo(() => buildGoalChart(livePrediction?.trajectoryPoints || []), [livePrediction]);

  const riskReward = useMemo(() => {
    if (!livePrediction) return null;
    const entry = Number(livePrediction.recommendedEntry);
    const stop = Number(livePrediction.recommendedStopLoss);
    const target = Number(livePrediction.recommendedTarget);
    const risk = Math.abs(entry - stop);
    const reward = Math.abs(target - entry);
    if (!(risk > 0) || !Number.isFinite(reward)) return null;
    return reward / risk;
  }, [livePrediction]);

  if (!isOpen) return null;

  const stance = livePrediction ? stanceLabel(livePrediction.feasibilityScore) : "--";
  const biasLabel = livePrediction
    ? livePrediction.recommendedPosition === "SHORT_STOCK"
      ? "SHORT / HEDGE"
      : livePrediction.recommendedPosition === "BUY_STOCK"
      ? "LONG"
      : livePrediction.recommendedPosition
    : "--";

  return (
    <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex justify-end transition-opacity">
      <div className="bg-[#0C100F] border-l border-white/[0.08] w-full max-w-xl h-full shadow-2xl flex flex-col font-sans text-[#F2F0E8] overflow-y-auto">
        {/* Header */}
        <div className="p-4 border-b border-white/[0.08] flex items-center justify-between bg-[#111614]">
          <div className="flex items-center space-x-2.5">
            <div className="p-2 rounded bg-[#161C19] border border-white/[0.08] text-[#C8A96B]">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-sm font-semibold tracking-wider uppercase flex items-center gap-2 text-[#F2F0E8]">
                AI Goal Matcher &amp; Life-Graphs Predictor
              </h2>
              <p className="text-[11px] text-[#68716C]">
                Model-estimated range for your target over {days} trading day{days === 1 ? "" : "s"}. Probabilistic reference, not a guarantee.
              </p>
            </div>
          </div>
          <button onClick={onClose} className="p-1.5 rounded text-[#68716C] hover:text-[#F2F0E8] hover:bg-[#161C19] transition-colors">
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="p-5 space-y-6 flex-1">
          {/* Goal Input Mode Tabs */}
          <div className="bg-[#111614] border border-white/[0.06] p-1 rounded flex space-x-1">
            {[
              { id: "PROFIT_INR" as const, label: "Target Profit (₹)" },
              { id: "RETURN_PCT" as const, label: "Target Return (%)" },
              { id: "PRICE_TARGET" as const, label: "Price Level (₹)" }
            ].map((tab) => (
              <button
                key={tab.id}
                onClick={() => setGoalSettings((prev) => ({ ...prev, goalType: tab.id }))}
                className={`flex-1 py-1.5 rounded text-xs font-medium transition-colors ${
                  goalSettings.goalType === tab.id
                    ? "bg-[#161C19] text-[#F2F0E8] border border-white/[0.08]"
                    : "text-[#68716C] hover:text-[#F2F0E8]"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          {/* Goal Parameters Form */}
          <div className="grid grid-cols-2 gap-4 bg-[#111614] border border-white/[0.06] rounded p-4 font-mono">
            {goalSettings.goalType === "PROFIT_INR" && (
              <div className="space-y-1">
                <label className="text-[10px] text-[#A7ADA8] font-semibold uppercase tracking-wider font-sans">Target Net Profit (₹)</label>
                <input
                  type="number"
                  value={goalSettings.targetProfitAmount}
                  onChange={(e) => setGoalSettings((prev) => ({ ...prev, targetProfitAmount: Number(e.target.value) }))}
                  className="w-full bg-[#0C100F] border border-white/[0.06] rounded px-3 py-2 text-sm font-semibold text-[#F2F0E8] focus:outline-none focus:border-[#159570]"
                />
              </div>
            )}

            {goalSettings.goalType === "RETURN_PCT" && (
              <div className="space-y-1">
                <label className="text-[10px] text-[#A7ADA8] font-semibold uppercase tracking-wider font-sans">Target Return %</label>
                <input
                  type="number"
                  value={goalSettings.targetReturnPct}
                  onChange={(e) => setGoalSettings((prev) => ({ ...prev, targetReturnPct: Number(e.target.value) }))}
                  className="w-full bg-[#0C100F] border border-white/[0.06] rounded px-3 py-2 text-sm font-semibold text-[#42A77A] focus:outline-none focus:border-[#159570]"
                />
              </div>
            )}

            {goalSettings.goalType === "PRICE_TARGET" && (
              <div className="space-y-1">
                <label className="text-[10px] text-[#A7ADA8] font-semibold uppercase tracking-wider font-sans">Target Stock Price (₹)</label>
                <input
                  type="number"
                  value={goalSettings.targetPrice}
                  onChange={(e) => setGoalSettings((prev) => ({ ...prev, targetPrice: Number(e.target.value) }))}
                  className="w-full bg-[#0C100F] border border-white/[0.06] rounded px-3 py-2 text-sm font-semibold text-[#F2F0E8] focus:outline-none focus:border-[#159570]"
                />
              </div>
            )}

            <div className="space-y-1">
              <label className="text-[10px] text-[#A7ADA8] font-semibold uppercase tracking-wider font-sans">Time Horizon (Days 1-20)</label>
              <input
                type="number"
                min={MIN_HORIZON_DAYS}
                max={MAX_HORIZON_DAYS}
                value={goalSettings.timeHorizonDays}
                onChange={(e) =>
                  setGoalSettings((prev) => ({ ...prev, timeHorizonDays: clampDays(Number(e.target.value)) }))
                }
                className="w-full bg-[#0C100F] border border-white/[0.06] rounded px-3 py-2 text-sm font-semibold text-[#F2F0E8] focus:outline-none focus:border-[#159570]"
              />
            </div>

            <div className="space-y-1">
              <label className="text-[10px] text-[#A7ADA8] font-semibold uppercase tracking-wider font-sans">Trading Capital (₹)</label>
              <input
                type="number"
                value={goalSettings.capitalAllocated}
                onChange={(e) => setGoalSettings((prev) => ({ ...prev, capitalAllocated: Number(e.target.value) }))}
                className="w-full bg-[#0C100F] border border-white/[0.06] rounded px-3 py-2 text-sm font-semibold text-[#F2F0E8] focus:outline-none focus:border-[#159570]"
              />
            </div>

            <div className="space-y-1">
              <label className="text-[10px] text-[#A7ADA8] font-semibold uppercase tracking-wider font-sans">Risk Appetite</label>
              <select
                value={goalSettings.riskTolerance}
                onChange={(e) => setGoalSettings((prev) => ({ ...prev, riskTolerance: e.target.value as any }))}
                className="w-full bg-[#0C100F] border border-white/[0.06] rounded px-3 py-2 text-xs font-semibold text-[#F2F0E8] focus:outline-none"
              >
                <option value="CONSERVATIVE">Conservative</option>
                <option value="MODERATE">Moderate</option>
                <option value="AGGRESSIVE">Aggressive</option>
              </select>
            </div>
          </div>

          {/* Error Banner (e.g. HTTP 503 when model/history is unavailable) */}
          {errorMessage && (
            <div className="flex items-start justify-between gap-3 bg-[#C45D62]/10 border border-[#C45D62]/30 rounded p-3 text-xs text-[#F2F0E8]">
              <div className="flex items-start gap-2">
                <AlertTriangle className="h-4 w-4 text-[#C45D62] shrink-0 mt-0.5" />
                <div>
                  <div className="font-semibold text-[#C45D62] uppercase tracking-wider text-[10px]">No goal prediction available</div>
                  <div className="text-[#D8DCDA] leading-relaxed mt-0.5">{errorMessage}</div>
                </div>
              </div>
              <button
                onClick={() => setRetryNonce((n) => n + 1)}
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded border border-[#C45D62]/40 text-[11px] font-semibold text-[#F2F0E8] hover:bg-[#C45D62]/20 shrink-0"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Retry
              </button>
            </div>
          )}

          {/* Loading Placeholder */}
          {isLoading && !livePrediction && !errorMessage && (
            <div className="bg-[#111614] border border-white/[0.06] rounded p-6 flex items-center justify-center space-x-2 text-xs text-[#A7ADA8]">
              <Loader2 className="h-4 w-4 animate-spin text-[#159570]" />
              <span>Computing goal feasibility from live model forecast...</span>
            </div>
          )}

          {/* Live Life Graph & Trajectory Preview */}
          {livePrediction && (
            <div className="space-y-4">
              {/* Feasibility & Target Summary Banner */}
              <div className="grid grid-cols-3 gap-3 font-mono">
                <div className="bg-[#111614] border border-white/[0.06] rounded p-3 text-center">
                  <div className="text-[10px] text-[#68716C] uppercase font-sans">Goal Target</div>
                  <div className="text-sm font-bold text-[#F2F0E8] mt-0.5">₹{Number(livePrediction.targetPrice).toFixed(2)}</div>
                  <div className={`text-[10px] ${livePrediction.expectedReturnPct >= 0 ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                    {livePrediction.expectedReturnPct >= 0 ? "+" : ""}{Number(livePrediction.expectedReturnPct).toFixed(2)}%
                  </div>
                </div>

                <div className="bg-[#111614] border border-white/[0.06] rounded p-3 text-center">
                  <div className="text-[10px] text-[#68716C] uppercase font-sans">Feasibility Score</div>
                  <div className="text-sm font-bold text-[#C8A96B] mt-0.5">{Number(livePrediction.feasibilityScore).toFixed(1)}/100</div>
                  <div className="text-[10px] text-[#68716C]">{stance} feasibility</div>
                </div>

                <div className="bg-[#111614] border border-white/[0.06] rounded p-3 text-center">
                  <div className="text-[10px] text-[#68716C] uppercase font-sans">Est. Reward / Risk</div>
                  <div className="text-sm font-bold text-[#42A77A] mt-0.5">
                    {riskReward !== null ? `1 : ${riskReward.toFixed(2)}` : "--"}
                  </div>
                  <div className="text-[10px] text-[#68716C]">Stop: ₹{Number(livePrediction.recommendedStopLoss).toFixed(2)}</div>
                </div>
              </div>

              {/* Multi-Scenario "Life Graph" Chart */}
              <div className="bg-[#111614] border border-white/[0.06] rounded p-4 space-y-2">
                <div className="flex items-center justify-between text-xs font-sans">
                  <span className="font-semibold text-[#F2F0E8] flex items-center gap-1.5 uppercase tracking-wider">
                    <BarChart2 className="h-4 w-4 text-[#159570]" />
                    MODEL TRAJECTORY &amp; CONFIDENCE RANGE
                  </span>
                  <span className="text-[10px] text-[#C8A96B] bg-[#161C19] px-2 py-0.5 rounded border border-[#C8A96B]/30 font-mono">
                    CQR-CALIBRATED
                  </span>
                </div>

                <div className="h-40 w-full relative pt-2">
                  {chart ? (
                    <svg className="w-full h-full" viewBox="0 0 400 120" preserveAspectRatio="none">
                      <defs>
                        <linearGradient id="drawerCone" x1="0%" y1="0%" x2="100%" y2="0%">
                          <stop offset="0%" stopColor="#159570" stopOpacity="0.18" />
                          <stop offset="100%" stopColor="#159570" stopOpacity="0.02" />
                        </linearGradient>
                      </defs>
                      <path d={chart.band} fill="url(#drawerCone)" />
                      <path d={chart.bull} fill="none" stroke="#42A77A" strokeWidth="1.5" strokeDasharray="4,4" />
                      <path d={chart.goal} fill="none" stroke="#159570" strokeWidth="2.5" />
                      <path d={chart.base} fill="none" stroke="#C8A96B" strokeWidth="1.5" strokeDasharray="3,3" />
                      <path d={chart.bear} fill="none" stroke="#C45D62" strokeWidth="1.5" strokeDasharray="3,3" />
                    </svg>
                  ) : (
                    <div className="h-full flex items-center justify-center text-[11px] text-[#68716C]">
                      No model trajectory points returned for this horizon.
                    </div>
                  )}
                </div>

                <div className="flex items-center justify-between text-[10px] text-[#A7ADA8] border-t border-white/[0.04] pt-2">
                  <div className="flex items-center space-x-1.5">
                    <span className="w-2.5 h-1 bg-[#159570] rounded-full" />
                    <span>Goal Path</span>
                  </div>
                  <div className="flex items-center space-x-1.5">
                    <span className="w-2.5 h-1 bg-[#C8A96B] rounded-full" />
                    <span>Model Base Path</span>
                  </div>
                  <div className="flex items-center space-x-1.5">
                    <span className="w-2.5 h-1 bg-[#42A77A] rounded-full" />
                    <span>Bullish Scenario</span>
                  </div>
                  <div className="flex items-center space-x-1.5">
                    <span className="w-2.5 h-1 bg-[#C45D62] rounded-full" />
                    <span>Bearish Scenario</span>
                  </div>
                </div>
              </div>

              {/* Feasibility & Safety Check Card */}
              <div className="bg-[#111614] border border-[#159570]/30 rounded p-4 space-y-3 font-sans">
                <div className="flex items-center justify-between border-b border-white/[0.06] pb-2">
                  <div className="flex items-center space-x-2">
                    <Sparkles className="h-4 w-4 text-[#159570]" />
                    <span className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider">
                      Model Feasibility &amp; Risk Check
                    </span>
                  </div>
                  <span className="text-[10px] font-mono text-[#42A77A] bg-[#159570]/15 px-2 py-0.5 rounded border border-[#159570]/30">
                    Score: {Number(livePrediction.feasibilityScore).toFixed(1)}/100
                  </span>
                </div>

                {livePrediction.feasibilityDiagnosis && (
                  <div className="text-xs text-[#D8DCDA] leading-relaxed p-2.5 rounded bg-[#0C100F] border border-white/[0.04]">
                    {livePrediction.feasibilityDiagnosis}
                  </div>
                )}

                {livePrediction.safetyChecklist && livePrediction.safetyChecklist.length > 0 && (
                  <div className="space-y-1.5 pt-1">
                    <span className="text-[10px] text-[#A7ADA8] font-semibold uppercase tracking-wider block">
                      Risk Checklist (derived from model output):
                    </span>
                    {livePrediction.safetyChecklist.map((item, idx) => (
                      <div key={idx} className="flex items-start space-x-2 text-xs bg-[#0C100F]/60 p-2 rounded border border-white/[0.03]">
                        <CheckCircle2 className="h-3.5 w-3.5 text-[#42A77A] shrink-0 mt-0.5" />
                        <div>
                          <strong className="text-[#F2F0E8] text-[11px] block">
                            {item.title}
                            {item.status && (
                              <span
                                className={`ml-1.5 px-1.5 py-0.5 rounded-[2px] text-[9px] font-mono font-semibold ${
                                  item.status === "PASS"
                                    ? "bg-[#159570]/15 text-[#42A77A]"
                                    : item.status === "FAIL"
                                    ? "bg-[#C45D62]/15 text-[#C45D62]"
                                    : "bg-[#C8A96B]/15 text-[#C8A96B]"
                                }`}
                              >
                                {item.status}
                              </span>
                            )}
                          </strong>
                          <span className="text-[#A7ADA8] text-[11px] leading-tight block">{item.detail}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}

                {livePrediction.traderActionSummary && (
                  <div className="flex items-start space-x-2 bg-[#159570]/10 p-2.5 rounded border border-[#159570]/25 text-xs text-[#F2F0E8]">
                    <Lightbulb className="h-4 w-4 text-[#C8A96B] shrink-0 mt-0.5" />
                    <div>
                      <strong className="text-[#C8A96B] text-[11px] uppercase tracking-wide block">Model Summary (Reference):</strong>
                      <span className="text-[#D8DCDA] leading-tight">{livePrediction.traderActionSummary}</span>
                    </div>
                  </div>
                )}
              </div>

              {/* Reference Levels derived from model output */}
              <div className="bg-[#111614] border border-white/[0.06] rounded p-4 space-y-2.5">
                <div className="text-xs font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center justify-between font-sans">
                  <span>Reference Levels</span>
                  <span className="text-[#C8A96B] font-semibold font-mono">MODEL BIAS: {biasLabel}</span>
                </div>
                <div className="grid grid-cols-2 gap-2 text-xs font-mono">
                  <div className="bg-[#0C100F] p-2.5 rounded border border-white/[0.04]">
                    <span className="text-[10px] text-[#68716C] block font-sans">Reference Entry</span>
                    <div className="font-semibold text-[#F2F0E8]">₹{Number(livePrediction.recommendedEntry).toFixed(2)}</div>
                  </div>
                  <div className="bg-[#0C100F] p-2.5 rounded border border-white/[0.04]">
                    <span className="text-[10px] text-[#68716C] block font-sans">Reference Target</span>
                    <div className="font-semibold text-[#42A77A]">₹{Number(livePrediction.recommendedTarget).toFixed(2)}</div>
                  </div>
                  <div className="bg-[#0C100F] p-2.5 rounded border border-white/[0.04]">
                    <span className="text-[10px] text-[#68716C] block font-sans">Reference Stop Loss</span>
                    <div className="font-semibold text-[#C45D62]">₹{Number(livePrediction.recommendedStopLoss).toFixed(2)}</div>
                  </div>
                  <div className="bg-[#0C100F] p-2.5 rounded border border-white/[0.04]">
                    <span className="text-[10px] text-[#68716C] block font-sans">Suggested Qty</span>
                    <div className="font-semibold text-[#F2F0E8]">{livePrediction.suggestedLotsOrQty} Shares</div>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Footer Apply Button */}
        <div className="p-4 border-t border-white/[0.08] bg-[#111614] flex space-x-3">
          <button
            onClick={onClose}
            className="px-4 py-2.5 rounded border border-white/[0.08] text-[#A7ADA8] hover:bg-[#161C19] hover:text-[#F2F0E8] text-xs font-medium transition-colors"
          >
            Cancel
          </button>
          <button
            disabled={!livePrediction || isLoading}
            onClick={() => {
              if (livePrediction) {
                onApplyPrediction(livePrediction);
                onClose();
              }
            }}
            className={`flex-1 flex items-center justify-center space-x-2 font-semibold py-2.5 rounded text-xs uppercase tracking-wider transition-colors ${
              livePrediction && !isLoading
                ? "bg-[#159570] hover:bg-[#0E6B50] text-[#F2F0E8]"
                : "bg-[#161C19] text-[#68716C] cursor-not-allowed border border-white/[0.06]"
            }`}
          >
            {isLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4 text-[#C8A96B]" />}
            <span>{livePrediction ? "APPLY MODEL TRAJECTORY TO CHART" : "AWAITING LIVE PREDICTION"}</span>
            <ArrowRight className="h-4 w-4" />
          </button>
        </div>
      </div>
    </div>
  );
};
