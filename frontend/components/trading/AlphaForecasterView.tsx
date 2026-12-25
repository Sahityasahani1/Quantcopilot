"use client";

import React, { useState, useEffect, useMemo } from "react";
import { usePortfolioStore } from "../../store/usePortfolioStore";
import { DeepForecastData, DRLAgentSignal } from "../../types/strategy";
import { getApiBaseUrl } from "../../lib/api";
import {
  Compass,
  Layers,
  Send,
  Sliders,
  CheckCircle2,
  BrainCircuit,
  Crosshair,
  Lightbulb,
  ArrowUpRight,
  ArrowDownRight,
  RefreshCw,
  AlertTriangle
} from "lucide-react";

const SUPPORTED_TICKERS = [
  { symbol: "RELIANCE", name: "Reliance Industries", sector: "Energy / Telecom" },
  { symbol: "TCS", name: "Tata Consultancy Services", sector: "IT Services" },
  { symbol: "HDFCBANK", name: "HDFC Bank Ltd", sector: "Banking / Financials" },
  { symbol: "INFY", name: "Infosys Ltd", sector: "IT Services" },
  { symbol: "ICICIBANK", name: "ICICI Bank Ltd", sector: "Banking / Financials" },
  { symbol: "SBIN", name: "State Bank of India", sector: "PSU Banking" },
  { symbol: "BHARTIARTL", name: "Bharti Airtel Ltd", sector: "Telecom" },
  { symbol: "ITC", name: "ITC Limited", sector: "FMCG / Tobacco" },
  { symbol: "LT", name: "Larsen & Toubro Ltd", sector: "Capital Goods" },
  { symbol: "BAJFINANCE", name: "Bajaj Finance Ltd", sector: "Financial Services" },
  { symbol: "TATAMOTORS", name: "Tata Motors Ltd", sector: "Automotive" },
  { symbol: "NIFTY 50", name: "Nifty 50 Index", sector: "Broad Market Index" },
  { symbol: "BANKNIFTY", name: "Bank Nifty Index", sector: "Banking Sector Index" }
];

const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

const fmtInr = (v: number): string =>
  `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

export const AlphaForecasterView: React.FC = () => {
  const { addPosition, setActiveTab, setSelectedFnoSymbol } = usePortfolioStore();
  const [selectedSymbol, setSelectedSymbol] = useState<string>("RELIANCE");
  const [forecastData, setForecastData] = useState<DeepForecastData | null>(null);
  const [drlSignal, setDrlSignal] = useState<DRLAgentSignal | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [hoveredStepIndex, setHoveredStepIndex] = useState<number | null>(null);
  const [kellyFraction, setKellyFraction] = useState<number>(0.5); // Half-Kelly default
  const [deploymentStatus, setDeploymentStatus] = useState<string | null>(null);

  const fetchAlphaData = async (symbol: string) => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const [fcRes, sigRes] = await Promise.all([
        fetch(`${getApiBaseUrl()}/api/v1/strategy/deep-forecast/${encodeURIComponent(symbol)}`, { cache: "no-store" }),
        fetch(`${getApiBaseUrl()}/api/v1/strategy/drl-agent/${encodeURIComponent(symbol)}`, { cache: "no-store" })
      ]);

      if (fcRes.ok) {
        const fcJson = await fcRes.json();
        setForecastData(fcJson);
      } else {
        let detail = `HTTP ${fcRes.status}`;
        try {
          const body = await fcRes.json();
          if (typeof body?.detail === "string") detail = `${detail}: ${body.detail}`;
        } catch {
          /* ignore parse error */
        }
        setForecastData(null);
        setErrorMessage(`Forecast unavailable for ${symbol} (${detail}).`);
      }

      if (sigRes.ok) {
        const sigJson = await sigRes.json();
        setDrlSignal(sigJson);
      } else {
        setDrlSignal(null);
      }
    } catch (err: any) {
      console.error("Error fetching 18-Alpha Forecaster data:", err);
      setForecastData(null);
      setDrlSignal(null);
      setErrorMessage(err?.message || `Forecast unavailable for ${symbol}.`);
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    setForecastData(null);
    setDrlSignal(null);
    setDeploymentStatus(null);
    fetchAlphaData(selectedSymbol);
  }, [selectedSymbol]);

  // 18-Alpha factor list is produced by the backend from live features and model weights.
  const alphaFactors = useMemo(
    () => (Array.isArray(forecastData?.alphaFactors) ? forecastData!.alphaFactors! : []),
    [forecastData]
  );
  const availableAlphaCount = useMemo(
    () => alphaFactors.filter((a) => a.available !== false).length,
    [alphaFactors]
  );

  // SVG Quantile Fan Chart Calculations
  const fanWidth = 900;
  const fanHeight = 360;
  const padding = { top: 25, right: 40, bottom: 35, left: 65 };

  const trajectory = useMemo(
    () => (Array.isArray(forecastData?.trajectory) ? forecastData!.trajectory : []),
    [forecastData]
  );
  const currentPrice: number | null =
    isNum(forecastData?.currentPrice) && forecastData!.currentPrice > 0
      ? forecastData!.currentPrice
      : null;

  const fanGeometry = useMemo(() => {
    if (!trajectory.length || currentPrice === null) return null;

    let min = currentPrice;
    let max = currentPrice;

    for (const pt of trajectory) {
      if (pt.lowerConfidence95 < min) min = pt.lowerConfidence95;
      if (pt.bearishPrice < min) min = pt.bearishPrice;
      if (pt.upperConfidence95 > max) max = pt.upperConfidence95;
      if (pt.bullishPrice > max) max = pt.bullishPrice;
    }

    const range = (max - min) || 1;
    const paddedMin = min - range * 0.05;
    const paddedMax = max + range * 0.05;

    const chartW = fanWidth - padding.left - padding.right;
    const chartH = fanHeight - padding.top - padding.bottom;

    const getY = (val: number) => {
      const norm = (val - paddedMin) / (paddedMax - paddedMin);
      return fanHeight - padding.bottom - norm * chartH;
    };

    const getX = (idx: number, total: number) => {
      return padding.left + (idx / Math.max(1, total - 1)) * chartW;
    };

    const totalSteps = trajectory.length + 1;

    // Origin point at current spot
    const originX = padding.left;
    const originY = getY(currentPrice);

    const points = trajectory.map((pt, idx) => ({
      data: pt,
      x: getX(idx + 1, totalSteps),
      y: getY(pt.basePrice),
      yUpper95: getY(pt.upperConfidence95),
      yLower95: getY(pt.lowerConfidence95),
      yUpper80: getY(pt.upperConfidence80),
      yLower80: getY(pt.lowerConfidence80),
      yBull: getY(pt.bullishPrice),
      yBear: getY(pt.bearishPrice)
    }));

    // 95% Polygon
    const upper95Pts = [`${originX},${originY}`, ...points.map((p) => `${p.x},${p.yUpper95}`)];
    const lower95Pts = [...points.map((p) => `${p.x},${p.yLower95}`).reverse(), `${originX},${originY}`];
    const poly95 = `${upper95Pts.join(" ")} ${lower95Pts.join(" ")}`;

    // 80% Polygon
    const upper80Pts = [`${originX},${originY}`, ...points.map((p) => `${p.x},${p.yUpper80}`)];
    const lower80Pts = [...points.map((p) => `${p.x},${p.yLower80}`).reverse(), `${originX},${originY}`];
    const poly80 = `${upper80Pts.join(" ")} ${lower80Pts.join(" ")}`;

    // Median path
    const medianPts = [`M ${originX} ${originY}`, ...points.map((p) => `L ${p.x} ${p.y}`)].join(" ");
    const bullPts = [`M ${originX} ${originY}`, ...points.map((p) => `L ${p.x} ${p.yBull}`)].join(" ");
    const bearPts = [`M ${originX} ${originY}`, ...points.map((p) => `L ${p.x} ${p.yBear}`)].join(" ");

    return {
      minVal: paddedMin,
      maxVal: paddedMax,
      fanPoints: points,
      polygon95: poly95,
      polygon80: poly80,
      pathMedian: medianPts,
      pathBullish: bullPts,
      pathBearish: bearPts
    };
  }, [trajectory, currentPrice]);

  const fanPoints = fanGeometry?.fanPoints ?? [];
  const lastTrajectoryPoint = trajectory.length > 0 ? trajectory[trajectory.length - 1] : null;
  const invalidationLevel = isNum(forecastData?.invalidationLevel) ? forecastData!.invalidationLevel! : null;

  const suggestedQuantity =
    isNum(drlSignal?.recommendedQuantity) && drlSignal!.recommendedQuantity! > 0
      ? Math.round(drlSignal!.recommendedQuantity! * kellyFraction * 2)
      : null;

  const handleDeploySignal = () => {
    if (currentPrice === null || suggestedQuantity === null || suggestedQuantity <= 0) {
      setDeploymentStatus("Cannot place order until live price and a valid AI quantity are available.");
      setTimeout(() => setDeploymentStatus(null), 4000);
      return;
    }
    const side = drlSignal?.recommendedAction === "SHORT" ? "SHORT" : "LONG";

    addPosition({
      symbol: selectedSymbol,
      quantity: suggestedQuantity,
      entry_price: currentPrice,
      side: side as "LONG" | "SHORT",
      leverage: 1.0
    });

    setDeploymentStatus(
      `Position Deployed: ${suggestedQuantity} shares of ${selectedSymbol} (${side}) at ${fmtInr(currentPrice)}`
    );
    setTimeout(() => setDeploymentStatus(null), 4000);
  };

  // Target / reward-risk derived strictly from model trajectory & invalidation level
  const targetUpper95 = isNum(lastTrajectoryPoint?.upperConfidence95) ? lastTrajectoryPoint!.upperConfidence95 : null;
  const medianTarget = isNum(lastTrajectoryPoint?.basePrice) ? lastTrajectoryPoint!.basePrice : null;
  const riskRewardText = (() => {
    if (currentPrice === null || medianTarget === null || invalidationLevel === null) return "--";
    const risk = currentPrice - invalidationLevel;
    const reward = medianTarget - currentPrice;
    if (!(risk > 0) || !(reward > 0)) return "--";
    return `1 : ${(reward / risk).toFixed(2)}`;
  })();

  const trend = forecastData?.dominantTrend;
  const trendColor =
    trend === "BULLISH" ? "text-[#42A77A]" : trend === "BEARISH" ? "text-[#C45D62]" : "text-[#A7ADA8]";
  const driftValue = isNum(forecastData?.expectedDriftPct) ? forecastData!.expectedDriftPct : null;
  const confidenceValue = isNum(forecastData?.trendConfidence) ? forecastData!.trendConfidence : null;

  return (
    <div className="space-y-6 max-w-[1600px] mx-auto text-[#F2F0E8] font-sans pb-16">
      {/* 1. Header & Stock Selector Bar */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-4 md:p-5 space-y-4 shadow-sm">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 border-b border-white/[0.065] pb-4">
          <div className="flex items-center space-x-3">
            <div className="p-2 rounded-xs bg-[#161C19] border border-white/[0.065] text-[#C8A96B]">
              <BrainCircuit className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center space-x-2">
                <h2 className="text-sm font-semibold font-sans text-[#F2F0E8] tracking-wide uppercase">
                  PRICE FORECAST &amp; OUTLOOK RANGE
                </h2>
                <span className="text-[10px] font-mono px-2 py-0.5 bg-[#C8A96B]/15 text-[#C8A96B] border border-[#C8A96B]/30 rounded-xs font-semibold">
                  AI FORECAST
                </span>
              </div>
              <p className="text-xs text-[#A7ADA8] font-sans mt-0.5">
                An AI read of 18 market signals, with a likely price range over the coming days.
              </p>
            </div>
          </div>

          {/* Selector & Live Ticker Bar */}
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center space-x-2 bg-[#0C100F] border border-white/[0.065] rounded-xs px-3 py-1.5">
              <span className="text-[10px] text-[#68716C] uppercase font-sans">STOCK:</span>
              <select
                value={selectedSymbol}
                onChange={(e) => setSelectedSymbol(e.target.value)}
                className="bg-transparent text-xs font-mono font-semibold text-[#F2F0E8] outline-none cursor-pointer"
              >
                {SUPPORTED_TICKERS.map((t) => (
                  <option key={t.symbol} value={t.symbol} className="bg-[#111614] text-[#F2F0E8]">
                    {t.symbol} &bull; {t.name}
                  </option>
                ))}
              </select>
            </div>

            <button
              onClick={() => fetchAlphaData(selectedSymbol)}
              disabled={isLoading}
              className="flex items-center space-x-1.5 bg-[#161C19] hover:bg-[#1B2420] text-[#A7ADA8] hover:text-[#F2F0E8] border border-white/[0.065] px-2.5 py-1.5 rounded-xs text-xs font-sans transition-all"
              title="Refresh forecast"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${isLoading ? "animate-spin text-[#159570]" : ""}`} />
              <span>Refresh</span>
            </button>
          </div>
        </div>

        {errorMessage && (
          <div className="flex items-start justify-between gap-3 bg-[#C45D62]/10 border border-[#C45D62]/30 rounded-xs p-3 text-xs">
            <div className="flex items-start gap-2">
              <AlertTriangle className="h-4 w-4 text-[#C45D62] shrink-0 mt-0.5" />
              <div>
                <div className="font-semibold text-[#C45D62] uppercase tracking-wider text-[10px] font-sans">
                  Live forecast unavailable
                </div>
                <div className="text-[#D8DCDA] leading-relaxed mt-0.5">{errorMessage}</div>
              </div>
            </div>
            <button
              onClick={() => fetchAlphaData(selectedSymbol)}
              disabled={isLoading}
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded border border-[#C45D62]/40 text-[11px] font-semibold text-[#F2F0E8] hover:bg-[#C45D62]/20 shrink-0"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Retry
            </button>
          </div>
        )}

        {/* Telemetry Strip: CMP, Trend, Confidence, Drift, Invalidation, AI call */}
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 font-mono text-xs">
          <div className="bg-[#0C100F] border border-white/[0.04] rounded-xs p-3 space-y-1">
            <div className="text-[10px] text-[#68716C] uppercase font-sans">Current price</div>
            <div className="text-base font-bold text-[#F2F0E8] font-mono-numbers">
              {currentPrice !== null ? fmtInr(currentPrice) : "--"}
            </div>
          </div>

          <div className="bg-[#0C100F] border border-white/[0.04] rounded-xs p-3 space-y-1">
            <div className="text-[10px] text-[#68716C] uppercase font-sans">Trend</div>
            <div className={`text-sm font-bold flex items-center gap-1 ${trendColor}`}>
              {trend === "BULLISH" && <ArrowUpRight className="h-4 w-4" />}
              {trend === "BEARISH" && <ArrowDownRight className="h-4 w-4" />}
              <span>{trend || "--"}</span>
            </div>
          </div>

          <div className="bg-[#0C100F] border border-white/[0.04] rounded-xs p-3 space-y-1">
            <div className="text-[10px] text-[#68716C] uppercase font-sans">Confidence</div>
            <div className="text-base font-bold text-[#C8A96B] font-mono-numbers">
              {confidenceValue !== null ? `${confidenceValue.toFixed(1)}%` : "--"}
            </div>
          </div>

          <div className="bg-[#0C100F] border border-white/[0.04] rounded-xs p-3 space-y-1">
            <div className="text-[10px] text-[#68716C] uppercase font-sans">Expected 20-day move</div>
            <div
              className={`text-base font-bold font-mono-numbers ${
                driftValue === null ? "text-[#68716C]" : driftValue >= 0 ? "text-[#42A77A]" : "text-[#C45D62]"
              }`}
            >
              {driftValue !== null ? `${driftValue >= 0 ? "+" : ""}${driftValue.toFixed(2)}%` : "--"}
            </div>
          </div>

          <div className="bg-[#0C100F] border border-white/[0.04] rounded-xs p-3 space-y-1">
            <div className="text-[10px] text-[#68716C] uppercase font-sans">Idea is wrong below</div>
            <div className="text-base font-bold text-[#C45D62] font-mono-numbers">
              {invalidationLevel !== null ? fmtInr(invalidationLevel) : "--"}
            </div>
          </div>

          <div className="bg-[#0C100F] border border-white/[0.04] rounded-xs p-3 space-y-1">
            <div className="text-[10px] text-[#68716C] uppercase font-sans">AI call</div>
            <div className="text-sm font-bold text-[#159570]">
              {drlSignal?.recommendedAction || "--"}
            </div>
          </div>
        </div>

        {deploymentStatus && (
          <div className="bg-[#159570]/15 border border-[#159570]/30 text-[#42A77A] px-3 py-2 rounded-xs text-xs flex items-center space-x-2">
            <CheckCircle2 className="h-4 w-4 shrink-0" />
            <span>{deploymentStatus}</span>
          </div>
        )}
      </div>

      {/* 2. Probabilistic Quantile Uncertainty Fan Chart (Cone of Uncertainty) */}
      <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-4 shadow-sm">
        <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-2 border-b border-white/[0.065] pb-3">
          <div className="flex items-center space-x-2">
            <Compass className="h-4 w-4 text-[#159570]" />
            <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
              PRICE RANGE OVER THE NEXT 20 DAYS
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs font-sans">
            <div className="flex items-center gap-1.5">
              <div className="w-2.5 h-2.5 rounded-xs bg-[#159570]/15 border border-[#159570]/30" />
              <span className="text-[#A7ADA8]">95% likely range</span>
            </div>
            <div className="flex items-center gap-1.5">
              <div className="w-2.5 h-2.5 rounded-xs bg-[#159570]/30 border border-[#159570]/50" />
              <span className="text-[#A7ADA8]">80% likely range</span>
            </div>
            <div className="flex items-center gap-1.5">
              <div className="w-3 h-0.5 bg-[#42A77A]" />
              <span className="text-[#42A77A] font-semibold">Most likely path</span>
            </div>
            <div className="flex items-center gap-1.5">
              <div className="w-3 h-0.5 bg-[#C45D62] border-dashed" />
              <span className="text-[#C45D62]">Worst-case floor</span>
            </div>
          </div>
        </div>

        {/* SVG Quantile Fan Chart Canvas */}
        <div className="relative w-full overflow-hidden bg-[#0C100F] p-2 rounded-xs border border-white/[0.065]">
          {fanGeometry ? (
            <svg
              viewBox={`0 0 ${fanWidth} ${fanHeight}`}
              className="w-full h-auto text-[#A7ADA8] select-none"
            >
              <defs>
                <linearGradient id="alphaFanGrad95" x1="0%" y1="0%" x2="100%" y2="0%">
                  <stop offset="0%" stopColor="#159570" stopOpacity="0.08" />
                  <stop offset="100%" stopColor="#0E6B50" stopOpacity="0.18" />
                </linearGradient>
                <linearGradient id="alphaFanGrad80" x1="0%" y1="0%" x2="100%" y2="0%">
                  <stop offset="0%" stopColor="#159570" stopOpacity="0.22" />
                  <stop offset="100%" stopColor="#0E6B50" stopOpacity="0.36" />
                </linearGradient>
              </defs>

              {/* Horizontal Price Grid Lines */}
              {[0.2, 0.4, 0.6, 0.8].map((pct, idx) => {
                const y = padding.top + pct * (fanHeight - padding.top - padding.bottom);
                const val = fanGeometry.maxVal - pct * (fanGeometry.maxVal - fanGeometry.minVal);
                return (
                  <g key={idx}>
                    <line
                      x1={padding.left}
                      y1={y}
                      x2={fanWidth - padding.right}
                      y2={y}
                      stroke="rgba(255,255,255,0.05)"
                      strokeDasharray="4 4"
                      strokeWidth="1"
                    />
                    <text
                      x={padding.left - 8}
                      y={y + 3}
                      fontSize="9"
                      fontFamily="monospace"
                      fill="#68716C"
                      textAnchor="end"
                    >
                      ₹{Math.round(val).toLocaleString("en-IN")}
                    </text>
                  </g>
                );
              })}

              {/* 95% Confidence Fan Envelope */}
              {fanGeometry.polygon95 && (
                <polygon
                  points={fanGeometry.polygon95}
                  fill="url(#alphaFanGrad95)"
                  stroke="#159570"
                  strokeWidth="0.8"
                  strokeOpacity="0.3"
                />
              )}

              {/* 80% Confidence Fan Envelope */}
              {fanGeometry.polygon80 && (
                <polygon
                  points={fanGeometry.polygon80}
                  fill="url(#alphaFanGrad80)"
                  stroke="#159570"
                  strokeWidth="1"
                  strokeOpacity="0.45"
                />
              )}

              {/* Bullish Drift Path */}
              <path
                d={fanGeometry.pathBullish}
                fill="none"
                stroke="#42A77A"
                strokeWidth="1.5"
                strokeDasharray="4 3"
                strokeOpacity="0.8"
              />

              {/* Bearish Drift Path */}
              <path
                d={fanGeometry.pathBearish}
                fill="none"
                stroke="#C45D62"
                strokeWidth="1.5"
                strokeDasharray="4 3"
                strokeOpacity="0.8"
              />

              {/* Median Forecast Trajectory Line */}
              <path
                d={fanGeometry.pathMedian}
                fill="none"
                stroke="#42A77A"
                strokeWidth="2.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              />

              {/* X-Axis Horizon Labels */}
              {fanPoints.filter((_, idx) => idx % 4 === 0 || idx === fanPoints.length - 1).map((pt, idx) => (
                <text
                  key={idx}
                  x={pt.x}
                  y={fanHeight - 10}
                  fontSize="9"
                  fontFamily="monospace"
                  fill="#68716C"
                  textAnchor="middle"
                >
                  t+{pt.data.step}
                </text>
              ))}

              {/* Interactive Points on Median Line */}
              {fanPoints.map((pt, idx) => (
                <circle
                  key={idx}
                  cx={pt.x}
                  cy={pt.y}
                  r={hoveredStepIndex === idx ? 5 : 2.5}
                  fill="#42A77A"
                  stroke="#080A09"
                  strokeWidth={hoveredStepIndex === idx ? 2 : 1}
                  className="cursor-pointer transition-all duration-200"
                  onMouseEnter={() => setHoveredStepIndex(idx)}
                  onMouseLeave={() => setHoveredStepIndex(null)}
                />
              ))}
            </svg>
          ) : (
            <div className="h-[220px] flex items-center justify-center text-xs text-[#68716C]">
              {isLoading ? "Loading live forecast range..." : "No live forecast range loaded for this symbol."}
            </div>
          )}

          {/* Hover Step HUD Tooltip */}
          {hoveredStepIndex !== null && fanPoints[hoveredStepIndex] && (
            <div className="absolute top-3 right-4 bg-[#161C19]/95 border border-white/[0.1] rounded-xs p-3 shadow-2xl text-xs font-mono pointer-events-none z-10 space-y-1">
              <div className="text-[#F2F0E8] font-semibold border-b border-white/[0.065] pb-1 flex justify-between gap-4 font-sans">
                <span>Horizon Bar t+{fanPoints[hoveredStepIndex].data.step}</span>
                <span className="text-[#A7ADA8] font-mono">{fanPoints[hoveredStepIndex].data.timestamp}</span>
              </div>
              <div className="flex justify-between gap-4 text-[#F2F0E8] pt-0.5 tabular-nums">
                <span className="font-sans text-[#A7ADA8]">Median Projected:</span>
                <span className="font-semibold text-[#F2F0E8]">
                  ₹{fanPoints[hoveredStepIndex].data.basePrice.toLocaleString("en-IN", { minimumFractionDigits: 2 })}
                </span>
              </div>
              <div className="flex justify-between gap-4 text-[#A7ADA8] tabular-nums">
                <span className="font-sans text-[#68716C]">80% CI:</span>
                <span>
                  ₹{fanPoints[hoveredStepIndex].data.lowerConfidence80.toFixed(2)} - ₹
                  {fanPoints[hoveredStepIndex].data.upperConfidence80.toFixed(2)}
                </span>
              </div>
              <div className="flex justify-between gap-4 text-[#A7ADA8] tabular-nums">
                <span className="font-sans text-[#68716C]">95% CI:</span>
                <span>
                  ₹{fanPoints[hoveredStepIndex].data.lowerConfidence95.toFixed(2)} - ₹
                  {fanPoints[hoveredStepIndex].data.upperConfidence95.toFixed(2)}
                </span>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* 3. 18-Alpha Factor Scoring Matrix & Attention Weights */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Left 2 Cols: 18-Alpha Factor Matrix Table */}
        <div className="lg:col-span-2 bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-4">
          <div className="flex items-center justify-between border-b border-white/[0.065] pb-3">
            <div className="flex items-center space-x-2">
              <Layers className="h-4 w-4 text-[#159570]" />
              <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                WHAT'S MOVING THIS STOCK
              </span>
            </div>
            <span className="text-[10px] font-mono text-[#68716C]">
              {alphaFactors.length > 0
                ? `${availableAlphaCount} of ${alphaFactors.length} signals live`
                : "All 18 signals"}
            </span>
          </div>

          <div className="overflow-x-auto max-h-[460px] overflow-y-auto pr-1">
            {alphaFactors.length === 0 ? (
              <div className="py-10 text-center text-xs text-[#68716C]">
                {isLoading ? "Loading live factor scores..." : "No live factor data loaded for this symbol."}
              </div>
            ) : (
              <table className="w-full text-left text-xs font-mono tabular-nums">
                <thead className="sticky top-0 bg-[#0C100F] border-b border-white/[0.065] text-[10px] text-[#A7ADA8] uppercase font-sans z-10">
                  <tr>
                    <th className="py-2 px-2.5">Signal</th>
                    <th className="py-2 px-2">Category</th>
                    <th className="py-2 px-2 text-right">Strength</th>
                    <th className="py-2 px-2 text-right">Weight</th>
                    <th className="py-2 px-2 text-center">Stance</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.03]">
                  {alphaFactors.map((alpha) => {
                    const isAvailable = alpha.available !== false;
                    const isBull = alpha.stance === "BULLISH";
                    const isBear = alpha.stance === "BEARISH";
                    const z = isNum(alpha.zScore) ? alpha.zScore : null;
                    const w = isNum(alpha.weight) ? alpha.weight : null;

                    return (
                      <tr
                        key={alpha.id}
                        className={`transition-colors ${isAvailable ? "hover:bg-[#161C19]" : "opacity-60"}`}
                      >
                        <td className="py-2 px-2.5">
                          <div className="font-semibold text-[#F2F0E8]">{alpha.name}</div>
                          <div className="text-[10px] text-[#68716C] font-sans truncate max-w-[260px]">{alpha.desc}</div>
                        </td>
                        <td className="py-2 px-2">
                          <span className="px-1.5 py-0.5 rounded-xs text-[9px] bg-[#161C19] border border-white/[0.065] text-[#A7ADA8] font-sans">
                            {alpha.category}
                          </span>
                        </td>
                        <td
                          className={`py-2 px-2 text-right font-semibold ${
                            !isAvailable
                              ? "text-[#68716C]"
                              : z === null
                              ? "text-[#68716C]"
                              : z > 0
                              ? "text-[#42A77A]"
                              : z < 0
                              ? "text-[#C45D62]"
                              : "text-[#A7ADA8]"
                          }`}
                        >
                          {isAvailable && z !== null ? (z > 0 ? `+${z.toFixed(2)}` : z.toFixed(2)) : "--"}
                        </td>
                        <td className="py-2 px-2 text-right text-[#A7ADA8]">
                          {isAvailable && w !== null ? `${(w * 100).toFixed(1)}%` : "--"}
                        </td>
                        <td className="py-2 px-2 text-center">
                          {!isAvailable ? (
                            <span
                              className="px-2 py-0.5 rounded-xs text-[9px] font-semibold border bg-[#161C19] text-[#68716C] border-white/[0.065]"
                              title="Requires a live Level-2 order book connection"
                            >
                              UNAVAILABLE
                            </span>
                          ) : (
                            <span
                              className={`px-2 py-0.5 rounded-xs text-[9px] font-semibold border ${
                                isBull
                                  ? "bg-[#42A77A]/12 text-[#42A77A] border-[#42A77A]/25"
                                  : isBear
                                  ? "bg-[#C45D62]/12 text-[#C45D62] border-[#C45D62]/25"
                                  : "bg-[#161C19] text-[#A7ADA8] border-white/[0.065]"
                              }`}
                            >
                              {alpha.stance}
                            </span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </div>

        {/* Right Col: Sortino DRL Sizing & Execution Playbook */}
        <div className="space-y-4">
          {/* Sizing & Kelly Allocation Box */}
          <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-4 space-y-4">
            <div className="flex items-center justify-between border-b border-white/[0.065] pb-2">
              <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-1.5">
                <Sliders className="h-4 w-4 text-[#159570]" />
                POSITION SIZE
              </span>
              <span className="text-[10px] font-mono text-[#C8A96B]">AI</span>
            </div>

            <div className="space-y-3 font-mono text-xs">
              <div className="flex justify-between items-center">
                <span className="text-[#68716C] font-sans">Share of suggested size:</span>
                <span className="font-semibold text-[#F2F0E8] tabular-nums">{(kellyFraction * 100).toFixed(0)}% (recommended)</span>
              </div>

              <input
                type="range"
                min="0.10"
                max="1.0"
                step="0.05"
                value={kellyFraction}
                onChange={(e) => setKellyFraction(parseFloat(e.target.value))}
                className="w-full accent-[#159570] h-1.5 bg-[#161C19] rounded-xs cursor-pointer"
              />

              <div className="flex justify-between text-[10px] text-[#68716C]">
                <span>10% (Ultra Safe)</span>
                <span className="text-[#C8A96B]">50% (Recommended)</span>
                <span>100% (full size)</span>
              </div>

              <div className="bg-[#0C100F] border border-white/[0.04] rounded-xs p-3 space-y-2 pt-2">
                <div className="flex justify-between">
                  <span className="text-[#68716C] font-sans">Suggested Quantity:</span>
                  <span className="font-semibold text-[#F2F0E8]">
                    {suggestedQuantity !== null ? `${suggestedQuantity} units` : "--"}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-[#68716C] font-sans">Signal uncertainty:</span>
                  <span className="text-[#42A77A] font-semibold">
                    {isNum(drlSignal?.policyEntropy) ? `${drlSignal!.policyEntropy!.toFixed(3)}` : "--"}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-[#68716C] font-sans">Expected value:</span>
                  <span className="text-[#C8A96B] font-semibold">
                    {isNum(drlSignal?.stateValue)
                      ? `${drlSignal!.stateValue! >= 0 ? "+" : ""}${drlSignal!.stateValue!.toFixed(2)}`
                      : "--"}
                  </span>
                </div>
              </div>

              {/* Direct Deployment Button */}
              <button
                onClick={handleDeploySignal}
                disabled={currentPrice === null || suggestedQuantity === null || suggestedQuantity <= 0}
                className="w-full flex items-center justify-center gap-2 bg-[#159570] hover:bg-[#0E6B50] disabled:opacity-40 disabled:cursor-not-allowed text-[#F2F0E8] text-xs font-semibold uppercase tracking-wider py-2.5 rounded-xs transition-colors shadow-sm cursor-pointer"
              >
                <Send className="h-3.5 w-3.5" />
                <span>Place Order ({selectedSymbol})</span>
              </button>

              <button
                onClick={() => {
                  setSelectedFnoSymbol(selectedSymbol);
                  setActiveTab("fno_terminal");
                }}
                className="w-full flex items-center justify-center gap-2 bg-[#161C19] hover:bg-[#1B2420] text-[#A7ADA8] hover:text-[#F2F0E8] border border-white/[0.065] text-xs font-medium uppercase py-2 rounded-xs transition-colors cursor-pointer"
              >
                <Crosshair className="h-3.5 w-3.5 text-[#C8A96B]" />
                <span>Open in F&amp;O Options Matrix</span>
              </button>
            </div>
          </div>

          {/* Trader Execution Playbook */}
          <div className="bg-[#0C100F] border border-white/[0.065] rounded-sm p-4 space-y-3 font-sans text-xs">
            <div className="flex items-center space-x-2 border-b border-white/[0.065] pb-2 text-[#C8A96B]">
              <Lightbulb className="h-4 w-4" />
              <span className="font-semibold uppercase tracking-wider text-[#F2F0E8]">
                AI EXECUTION PLAYBOOK
              </span>
            </div>

            <p className="text-[#A7ADA8] leading-relaxed">
              {forecastData?.traderTakeaway ||
                forecastData?.forecastNarrative ||
                "No execution takeaway was produced for the current live forecast."}
            </p>

            <div className="grid grid-cols-2 gap-2 font-mono text-[11px] pt-1">
              <div className="bg-[#111614] border border-white/[0.04] p-2 rounded-xs">
                <span className="text-[#68716C] block font-sans text-[10px]">Upper 95% band:</span>
                <span className="text-[#42A77A] font-semibold">
                  {targetUpper95 !== null ? fmtInr(targetUpper95) : "--"}
                </span>
              </div>
              <div className="bg-[#111614] border border-white/[0.04] p-2 rounded-xs">
                <span className="text-[#68716C] block font-sans text-[10px]">Risk:Reward:</span>
                <span className="text-[#C8A96B] font-semibold">{riskRewardText}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
