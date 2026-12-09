"use client";

import React, { useState, useEffect, useMemo } from "react";
import { 
  DRLAgentSignal, 
  DRLBacktestResult, 
  DeepForecastData, 
  DRLActionType,
  DRLTradeLog
} from "../types/strategy";
import { usePortfolioStore } from "../store/usePortfolioStore";
import { 
  Bot, 
  TrendingUp, 
  TrendingDown, 
  Activity, 
  Zap, 
  ShieldAlert, 
  Sliders, 
  RefreshCw, 
  Layers, 
  Award, 
  BarChart3, 
  ArrowUpRight, 
  ArrowDownRight,
  Crosshair,
  Cpu,
  BrainCircuit,
  Eye,
  CheckCircle2,
  Send,
  Timer,
  Clock,
  Target,
  ShieldCheck,
  Compass,
  ExternalLink,
  XCircle,
  AlertTriangle,
  Loader2,
  Sparkles,
  Lightbulb,
  Info
} from "lucide-react";
import { getApiBaseUrl } from "../lib/api";
import { ApiError, newClientOrderId, placeOrder } from "../lib/oms";

const SUPPORTED_TICKERS = [
  { symbol: "RELIANCE", name: "Reliance Industries", type: "EQUITY" },
  { symbol: "TCS", name: "Tata Consultancy Services", type: "EQUITY" },
  { symbol: "HDFCBANK", name: "HDFC Bank", type: "EQUITY" },
  { symbol: "INFY", name: "Infosys", type: "EQUITY" },
  { symbol: "ICICIBANK", name: "ICICI Bank", type: "EQUITY" },
  { symbol: "SBIN", name: "State Bank of India", type: "EQUITY" },
  { symbol: "BHARTIARTL", name: "Bharti Airtel", type: "EQUITY" },
  { symbol: "ITC", name: "ITC Limited", type: "EQUITY" },
  { symbol: "LT", name: "Larsen & Toubro", type: "EQUITY" },
  { symbol: "HINDUNILVR", name: "Hindustan Unilever", type: "EQUITY" },
  { symbol: "BAJFINANCE", name: "Bajaj Finance", type: "EQUITY" },
  { symbol: "BAJAJFINSV", name: "Bajaj Finserv", type: "EQUITY" },
  { symbol: "MARUTI", name: "Maruti Suzuki India", type: "EQUITY" },
  { symbol: "TATAMOTORS", name: "Tata Motors", type: "EQUITY" },
  { symbol: "TATASTEEL", name: "Tata Steel", type: "EQUITY" },
  { symbol: "KOTAKBANK", name: "Kotak Mahindra Bank", type: "EQUITY" },
  { symbol: "AXISBANK", name: "Axis Bank", type: "EQUITY" },
  { symbol: "SUNPHARMA", name: "Sun Pharmaceutical", type: "EQUITY" },
  { symbol: "TITAN", name: "Titan Company", type: "EQUITY" },
  { symbol: "ULTRACEMCO", name: "UltraTech Cement", type: "EQUITY" },
  { symbol: "ASIANPAINT", name: "Asian Paints", type: "EQUITY" },
  { symbol: "M&M", name: "Mahindra & Mahindra", type: "EQUITY" },
  { symbol: "HCLTECH", name: "HCL Technologies", type: "EQUITY" },
  { symbol: "WIPRO", name: "Wipro", type: "EQUITY" },
  { symbol: "NTPC", name: "NTPC Limited", type: "EQUITY" },
  { symbol: "ONGC", name: "Oil & Natural Gas Corp", type: "EQUITY" },
  { symbol: "COALINDIA", name: "Coal India", type: "EQUITY" },
  { symbol: "ADANIENT", name: "Adani Enterprises", type: "EQUITY" },
  { symbol: "ADANIPORTS", name: "Adani Ports & SEZ", type: "EQUITY" },
  { symbol: "BEL", name: "Bharat Electronics", type: "EQUITY" },
  { symbol: "HAL", name: "Hindustan Aeronautics", type: "EQUITY" },
  { symbol: "JSWSTEEL", name: "JSW Steel", type: "EQUITY" },
  { symbol: "GRASIM", name: "Grasim Industries", type: "EQUITY" },
  { symbol: "HINDALCO", name: "Hindalco Industries", type: "EQUITY" },
  { symbol: "DIVISLAB", name: "Divi's Laboratories", type: "EQUITY" },
  { symbol: "NESTLEIND", name: "Nestle India", type: "EQUITY" },
  { symbol: "AMBUJACEM", name: "Ambuja Cement", type: "EQUITY" },
  { symbol: "SHREECEM", name: "Shree Cement", type: "EQUITY" },
  { symbol: "LICI", name: "Life Insurance Corp (LIC)", type: "EQUITY" },
  { symbol: "RPOWER", name: "RIR Power Electronics", type: "EQUITY" },
  { symbol: "NIFTY 50", name: "Nifty 50 Index", type: "INDEX" },
  { symbol: "BANKNIFTY", name: "Bank Nifty Index", type: "INDEX" }
];

/** The DRL engine emits PPO stance names; the workstation renders the 4 base actions. */
const normalizeDrlAction = (raw?: string): DRLActionType => {
  switch (raw) {
    case "BUY_LONG":
    case "LONG":
      return "LONG";
    case "SELL_SHORT":
    case "SHORT":
      return "SHORT";
    case "HEDGE_REDUCE":
    case "HEDGE":
      return "HEDGE";
    case "HOLD_WAIT":
    case "HOLD":
      return "HOLD";
    default:
      return "HOLD";
  }
};

export const StrategyLab: React.FC = () => {
  const { applyOmsFill, setActiveTab: setRootActiveTab } = usePortfolioStore();
  const [selectedSymbol, setSelectedSymbol] = useState<string>("RELIANCE");
  const [activeSubTab, setActiveSubTab] = useState<"DRL_AGENT" | "DEEP_FORECASTER">("DRL_AGENT");
  const [selectedHorizon, setSelectedHorizon] = useState<30 | 60 | 90>(90);
  
  // Backtest parameters
  const [capital, setCapital] = useState<number>(100000);
  const [leverage, setLeverage] = useState<number>(1.0);
  const [riskProfile, setRiskProfile] = useState<"CONSERVATIVE" | "BALANCED" | "AGGRESSIVE">("BALANCED");
  
  // Data states
  const [drlSignal, setDrlSignal] = useState<DRLAgentSignal | null>(null);
  const [backtestData, setBacktestData] = useState<DRLBacktestResult | null>(null);
  const [forecastData, setForecastData] = useState<DeepForecastData | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [hoveredForecastIndex, setHoveredForecastIndex] = useState<number | null>(null);
  const [deploymentNotification, setDeploymentNotification] = useState<{
    message: string;
    status: "FILLED" | "REJECTED" | "ERROR" | "SKIPPED";
    rule?: string;
    orderId?: string;
  } | null>(null);
  const [isDeploying, setIsDeploying] = useState<boolean>(false);
  const drlAction = normalizeDrlAction(drlSignal?.recommendedAction);

  // Fetch live signals and backtests
  const fetchStrategyData = async (symbol: string, horizon: number = selectedHorizon) => {
    setIsLoading(true);
    try {
      // 1. Fetch DRL Live Signal
      const sigRes = await fetch(`${getApiBaseUrl()}/api/v1/strategy/drl-agent/${encodeURIComponent(symbol)}`);
      if (sigRes.ok) {
        const sigJson = await sigRes.json();
        setDrlSignal({
          ...sigJson,
          recommendedAction: normalizeDrlAction(sigJson.recommendedAction),
          actionDistribution: (sigJson.actionDistribution || []).map(
            (item: { action?: string; probability: number; probPct: number; qValue: number }) => ({
              ...item,
              action: normalizeDrlAction(item.action),
            }),
          ),
        });
      }

      // 2. Fetch DRL Backtest Simulation
      const btRes = await fetch(`${getApiBaseUrl()}/api/v1/strategy/drl-backtest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol,
          initialCapital: capital,
          leverage,
          riskProfile
        })
      });
      if (btRes.ok) {
        const btJson = await btRes.json();
        setBacktestData(btJson);
      }

      // 3. Fetch Deep Forecaster (multi-horizon)
      const fcRes = await fetch(`${getApiBaseUrl()}/api/v1/strategy/deep-forecast/${encodeURIComponent(symbol)}?horizon=${horizon}`);
      if (fcRes.ok) {
        const fcJson = await fcRes.json();
        setForecastData(fcJson);
      }
    } catch (e) {
      console.error("Error fetching Strategy Lab data:", e);
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    fetchStrategyData(selectedSymbol, selectedHorizon);
  }, [selectedSymbol, selectedHorizon]);

  const handleRunBacktest = () => {
    fetchStrategyData(selectedSymbol, selectedHorizon);
  };

  const handleDeploySignal = async () => {
    if (!drlSignal) return;
    const action = normalizeDrlAction(drlSignal.recommendedAction);
    if (action === "HOLD") return;
    if (action === "HEDGE") {
      setDeploymentNotification({
        status: "SKIPPED",
        message: "HEDGE signals require index-option routing and are not auto-deployed from the Strategy Lab.",
      });
      setTimeout(() => setDeploymentNotification(null), 7000);
      return;
    }

    const side: "BUY" | "SELL" = action === "SHORT" ? "SELL" : "BUY";
    const positionSide: "LONG" | "SHORT" = action === "SHORT" ? "SHORT" : "LONG";
    const qty =
      drlSignal.recommendedQuantity ||
      Math.max(1, Math.floor(capital / Math.max(1, drlSignal.currentPrice)));

    setIsDeploying(true);
    try {
      const order = await placeOrder({
        client_order_id: newClientOrderId("drl"),
        symbol: drlSignal.symbol,
        exchange: "NSE",
        segment: "EQ",
        product_type: "INTRADAY",
        side,
        order_type: "MARKET",
        qty,
        ltp: drlSignal.currentPrice,
        stop_loss_price: drlSignal.suggestedStopLoss ?? null,
        target_price: drlSignal.suggestedTarget ?? null,
        algo_id: "strategy_lab_drl",
        strategy_version: "ppo_gae_v2",
        signal_id: drlSignal.timestamp,
      });

      if (order.status === "FILLED") {
        applyOmsFill({
          symbol: order.symbol,
          side: order.side,
          quantity: order.filled_qty || qty,
          price: drlSignal.currentPrice,
          leverage: leverage || 1.0,
        });
        setDeploymentNotification({
          status: "FILLED",
          orderId: order.id,
          message: `OMS filled ${order.filled_qty || qty} units of ${order.symbol} (${positionSide}) after pre-trade RMS.`,
        });
      } else {
        setDeploymentNotification({
          status: "REJECTED",
          rule: order.rejection_rule ?? undefined,
          message: order.rejection_reason ?? "Pre-trade risk rejected this signal.",
        });
      }
    } catch (err) {
      setDeploymentNotification({
        status: "ERROR",
        message: err instanceof ApiError ? err.message : "Order submission failed.",
      });
    } finally {
      setIsDeploying(false);
      setTimeout(() => setDeploymentNotification(null), 8000);
    }
  };

  const getActionColor = (action?: DRLActionType) => {
    switch (action) {
      case "LONG": return "text-[#42A77A] bg-[#159570]/15 border-[#159570]/30";
      case "SHORT": return "text-[#C45D62] bg-[#C45D62]/10 border-[#C45D62]/25";
      case "HEDGE": return "text-[#B89655] bg-[#B89655]/15 border-[#B89655]/30";
      case "HOLD": return "text-[#A7ADA8] bg-white/[0.04] border-white/[0.08]";
      default: return "text-[#42A77A] bg-[#159570]/15 border-[#159570]/30";
    }
  };

  // SVG Chart Dimensions for Equity Curve
  const chartWidth = 760;
  const chartHeight = 240;
  const padding = { top: 20, right: 30, bottom: 30, left: 60 };

  const equityPoints = backtestData?.equityCurve || [];
  
  const { minVal, maxVal, pathAgent, pathBench } = useMemo(() => {
    if (equityPoints.length < 2) return { minVal: 0, maxVal: 1, pathAgent: "", pathBench: "" };
    
    const allVals = equityPoints.flatMap(p => [p.agentEquity, p.benchmarkEquity]);
    const min = Math.min(...allVals) * 0.98;
    const max = Math.max(...allVals) * 1.02;
    const range = max - min || 1;

    const getX = (idx: number) => padding.left + (idx / (equityPoints.length - 1)) * (chartWidth - padding.left - padding.right);
    const getY = (val: number) => chartHeight - padding.bottom - ((val - min) / range) * (chartHeight - padding.top - padding.bottom);

    const agentCoords = equityPoints.map((p, i) => `${getX(i)},${getY(p.agentEquity)}`).join(" L ");
    const benchCoords = equityPoints.map((p, i) => `${getX(i)},${getY(p.benchmarkEquity)}`).join(" L ");

    return {
      minVal: min,
      maxVal: max,
      pathAgent: `M ${agentCoords}`,
      pathBench: `M ${benchCoords}`
    };
  }, [equityPoints]);

  // Quantile Fan Chart Calculations (Temporal Attention)
  const fanWidth = 760;
  const fanHeight = 260;
  const fanPadding = { top: 25, right: 35, bottom: 30, left: 65 };
  const trajectory = forecastData?.trajectory || [];

  const {
    minFanVal,
    maxFanVal,
    pathMedian,
    pathBullish,
    pathBearish,
    polygon95,
    polygon80,
    fanPoints
  } = useMemo(() => {
    if (!trajectory || trajectory.length < 2) {
      return {
        minFanVal: 0,
        maxFanVal: 1,
        pathMedian: "",
        pathBullish: "",
        pathBearish: "",
        polygon95: "",
        polygon80: "",
        fanPoints: []
      };
    }

    const allVals = trajectory.flatMap(p => [
      p.lowerConfidence95,
      p.upperConfidence95,
      p.basePrice,
      p.bullishPrice || p.upperConfidence80,
      p.bearishPrice || p.lowerConfidence80
    ]);
    const min = Math.min(...allVals) * 0.992;
    const max = Math.max(...allVals) * 1.008;
    const range = max - min || 1;

    const getX = (idx: number) => fanPadding.left + (idx / (trajectory.length - 1)) * (fanWidth - fanPadding.left - fanPadding.right);
    const getY = (val: number) => fanHeight - fanPadding.bottom - ((val - min) / range) * (fanHeight - fanPadding.top - fanPadding.bottom);

    const pts95Upper = trajectory.map((p, i) => `${getX(i)},${getY(p.upperConfidence95)}`);
    const pts95Lower = [...trajectory].reverse().map((p, i) => `${getX(trajectory.length - 1 - i)},${getY(p.lowerConfidence95)}`);
    const poly95 = `${pts95Upper.join(" ")} ${pts95Lower.join(" ")}`;

    const pts80Upper = trajectory.map((p, i) => `${getX(i)},${getY(p.upperConfidence80)}`);
    const pts80Lower = [...trajectory].reverse().map((p, i) => `${getX(trajectory.length - 1 - i)},${getY(p.lowerConfidence80)}`);
    const poly80 = `${pts80Upper.join(" ")} ${pts80Lower.join(" ")}`;

    const medianCoords = trajectory.map((p, i) => `${getX(i)},${getY(p.basePrice)}`).join(" L ");
    const bullishCoords = trajectory.map((p, i) => `${getX(i)},${getY(p.bullishPrice || p.upperConfidence80)}`).join(" L ");
    const bearishCoords = trajectory.map((p, i) => `${getX(i)},${getY(p.bearishPrice || p.lowerConfidence80)}`).join(" L ");

    const points = trajectory.map((p, i) => ({
      x: getX(i),
      y: getY(p.basePrice),
      data: p
    }));

    return {
      minFanVal: min,
      maxFanVal: max,
      pathMedian: `M ${medianCoords}`,
      pathBullish: `M ${bullishCoords}`,
      pathBearish: `M ${bearishCoords}`,
      polygon95: poly95,
      polygon80: poly80,
      fanPoints: points
    };
  }, [trajectory]);

  return (
    <div className="space-y-6 max-w-7xl mx-auto pb-16 font-sans text-[#F2F0E8]">
      {/* Top Header Strip */}
      <div className="flex flex-col md:flex-row items-start md:items-center justify-between gap-4 bg-[#111614] border border-white/[0.065] rounded-sm p-4 md:p-5">
        <div className="flex items-center space-x-3">
          <div className="p-2.5 bg-[#0C100F] border border-white/[0.065] rounded-sm text-[#159570]">
            <BrainCircuit className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center space-x-2">
              <h2 className="text-sm font-semibold font-sans tracking-wide text-[#F2F0E8] uppercase">
                STRATEGY LAB &amp; DEEP LEARNING STUDIO
              </h2>
              <span className="bg-[#161C19] text-[#A7ADA8] text-[10px] font-mono font-medium px-2 py-0.5 rounded-sm border border-white/[0.065]">
                PyTorch Neural Core
              </span>
            </div>
            <p className="text-xs text-[#A7ADA8] font-sans mt-0.5">
              Deep Reinforcement Learning (Actor-Critic) policy execution &amp; Multi-Horizon Attention Forecaster.
            </p>
          </div>
        </div>

        {/* Controls: Ticker Selector & SubTab switcher */}
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center bg-[#0C100F] border border-white/[0.065] rounded-sm p-0.5">
            <button
              onClick={() => setActiveSubTab("DRL_AGENT")}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-sm text-xs font-sans font-medium transition-all duration-150 ${
                activeSubTab === "DRL_AGENT"
                  ? "bg-[#161C19] text-[#F2F0E8] border border-white/[0.08] shadow-sm"
                  : "text-[#A7ADA8] hover:text-[#F2F0E8]"
              }`}
            >
              <Bot className="h-3.5 w-3.5" />
              DRL Policy Agent
            </button>
            <button
              onClick={() => setActiveSubTab("DEEP_FORECASTER")}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-sm text-xs font-sans font-medium transition-all duration-150 ${
                activeSubTab === "DEEP_FORECASTER"
                  ? "bg-[#161C19] text-[#F2F0E8] border border-white/[0.08] shadow-sm"
                  : "text-[#A7ADA8] hover:text-[#F2F0E8]"
              }`}
            >
              <Layers className="h-3.5 w-3.5" />
              Temporal Attention
            </button>
          </div>

          <select
            value={selectedSymbol}
            onChange={(e) => setSelectedSymbol(e.target.value)}
            className="bg-[#161C19] border border-white/[0.065] text-[#F2F0E8] text-xs font-mono font-medium rounded-sm px-3 py-1.5 outline-none focus:border-[#159570] transition-colors"
          >
            {SUPPORTED_TICKERS.map((t) => (
              <option key={t.symbol} value={t.symbol} className="bg-[#161C19] text-[#F2F0E8]">
                {t.symbol} ({t.name})
              </option>
            ))}
          </select>

          <button
            onClick={() => fetchStrategyData(selectedSymbol)}
            disabled={isLoading}
            className="flex items-center gap-1.5 bg-[#161C19] hover:bg-[#1B2420] text-[#F2F0E8] text-xs font-sans font-medium px-3 py-1.5 rounded-sm border border-white/[0.065] transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${isLoading ? "animate-spin text-[#159570]" : "text-[#A7ADA8]"}`} />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {/* Notification Toast for Position Deployment */}
      {deploymentNotification && (
        <div
          className={`flex items-center justify-between rounded-sm px-5 py-3.5 shadow-xl text-xs font-sans border ${
            deploymentNotification.status === "FILLED"
              ? "bg-[#161C19] border-[#159570]/40"
              : deploymentNotification.status === "REJECTED"
                ? "bg-[#1B1214] border-[#C45D62]/40"
                : "bg-[#1A1710] border-[#B89655]/40"
          }`}
        >
          <div className="flex items-center space-x-3">
            {deploymentNotification.status === "FILLED" ? (
              <CheckCircle2 className="h-4 w-4 text-[#42A77A] flex-shrink-0" />
            ) : deploymentNotification.status === "REJECTED" ? (
              <XCircle className="h-4 w-4 text-[#C45D62] flex-shrink-0" />
            ) : (
              <AlertTriangle className="h-4 w-4 text-[#B89655] flex-shrink-0" />
            )}
            <div>
              <span className="font-semibold text-[#F2F0E8] uppercase tracking-wide">
                {deploymentNotification.status === "FILLED"
                  ? "Live Order Filled"
                  : deploymentNotification.status === "REJECTED"
                    ? "RMS Rejected"
                    : deploymentNotification.status === "ERROR"
                      ? "Order Error"
                      : "Signal Not Auto-Deployed"}
                :
              </span>{" "}
              <span className="text-[#A7ADA8]">{deploymentNotification.message}</span>
              {deploymentNotification.rule && (
                <span className="ml-2 font-mono text-[#C45D62]">{deploymentNotification.rule}</span>
              )}
            </div>
          </div>
          <button
            onClick={() =>
              setRootActiveTab(
                deploymentNotification.status === "FILLED" ? "portfolio_lab" : "orders",
              )
            }
            className="flex items-center gap-1.5 px-3 py-1.5 bg-[#111614] hover:bg-[#1B2420] text-[#F2F0E8] border border-white/[0.065] rounded-sm text-xs font-medium transition-colors ml-4"
          >
            <span>
              {deploymentNotification.status === "FILLED" ? "View In Portfolio" : "Open Order Blotter"}
            </span>
            <ExternalLink className="h-3.5 w-3.5 text-[#A7ADA8]" />
          </button>
        </div>
      )}

      {/* Main Content Area */}
      <div key={activeSubTab} className="animate-fade-in-up">
        {activeSubTab === "DRL_AGENT" ? (
          <div className="space-y-6">

          {/* Top Row: Real-Time DRL Agent Signal Card + Action Probability Matrix + Feature Drivers */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            {/* Real-Time Neural Signal Badge Card with Target & Live Deployment */}
            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 flex flex-col justify-between space-y-4">
              <div className="flex items-center justify-between border-b border-white/[0.065] pb-3">
                <div className="flex items-center space-x-2">
                  <Cpu className="h-4 w-4 text-[#159570]" />
                  <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                    LIVE DRL AGENT DECISION
                  </span>
                </div>
                <span className="text-xs font-mono text-[#A7ADA8] tabular-nums">
                  {selectedSymbol} @ ₹{drlSignal?.currentPrice?.toLocaleString("en-IN") || "0.00"}
                </span>
              </div>

              <div className="flex items-center justify-between">
                <div>
                  <div className="text-[10px] font-sans text-[#A7ADA8] uppercase tracking-wider mb-1">Recommended Action</div>
                  <div className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-sm text-xs font-semibold font-mono border ${getActionColor(drlAction)}`}>
                    {drlAction === "LONG" && <TrendingUp className="h-3.5 w-3.5 text-[#42A77A]" />}
                    {drlAction === "SHORT" && <TrendingDown className="h-3.5 w-3.5 text-[#C45D62]" />}
                    {drlAction === "HEDGE" && <ShieldAlert className="h-3.5 w-3.5 text-[#B89655]" />}
                    {drlAction === "HOLD" && <Activity className="h-3.5 w-3.5 text-[#A7ADA8]" />}
                    {drlAction || "EVALUATING..."}
                  </div>
                </div>

                <div className="text-right font-mono">
                  <div className="text-[10px] font-sans text-[#A7ADA8] uppercase tracking-wider mb-1">Action Confidence</div>
                  <div className="text-2xl font-bold text-[#C8A96B] tabular-nums">
                    {drlSignal?.confidencePct || 0}%
                  </div>
                  <div className="text-[10px] text-[#68716C] tabular-nums">
                    Entropy: {drlSignal?.policyEntropy || 0.5}
                  </div>
                </div>
              </div>

              {/* Execution Targets & Suggested Bounds */}
              <div className="grid grid-cols-2 gap-2 text-xs font-mono bg-[#0C100F] border border-white/[0.065] rounded-sm p-3">
                <div>
                  <div className="text-[10px] text-[#A7ADA8] uppercase flex items-center gap-1 font-sans font-medium">
                    <Target className="h-3 w-3 text-[#159570]" />
                    Suggested Target
                  </div>
                  <div className="font-bold text-[#42A77A] mt-0.5 tabular-nums">
                    ₹{drlSignal?.suggestedTarget?.toLocaleString("en-IN") || "—"}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-[#A7ADA8] uppercase flex items-center gap-1 font-sans font-medium">
                    <ShieldCheck className="h-3 w-3 text-[#C45D62]" />
                    Stop Loss
                  </div>
                  <div className="font-bold text-[#C45D62] mt-0.5 tabular-nums">
                    ₹{drlSignal?.suggestedStopLoss?.toLocaleString("en-IN") || "—"}
                  </div>
                </div>
              </div>

              {/* Direct Deployment Button */}
              <button
                onClick={handleDeploySignal}
                disabled={!drlSignal || drlAction === "HOLD" || isDeploying}
                className="w-full flex items-center justify-center gap-2 bg-[#159570] hover:bg-[#0E6B50] text-[#F2F0E8] text-xs font-semibold font-sans uppercase tracking-wider py-2.5 rounded-sm transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
              >
                {isDeploying ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Send className="h-3.5 w-3.5" />
                )}
                <span>
                  {isDeploying
                    ? "Validating pre-trade RMS…"
                    : `Deploy Signal to OMS (${drlSignal?.recommendedQuantity || 1} Qty)`}
                </span>
              </button>
            </div>

            {/* Action Distribution Probabilities */}
            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-3">
              <div className="flex items-center justify-between border-b border-white/[0.065] pb-3">
                <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-1.5">
                  <BarChart3 className="h-4 w-4 text-[#159570]" />
                  POLICY ACTION PROBABILITIES
                </span>
                <span className="text-[10px] font-mono text-[#68716C]">Softmax Output</span>
              </div>

              <div className="space-y-2.5 pt-1">
                {(drlSignal?.actionDistribution || [
                  { action: "LONG", probability: 0.68, probPct: 68.0, qValue: 1.42 },
                  { action: "HEDGE", probability: 0.16, probPct: 16.0, qValue: 0.58 },
                  { action: "HOLD", probability: 0.11, probPct: 11.0, qValue: 0.12 },
                  { action: "SHORT", probability: 0.05, probPct: 5.0, qValue: -0.84 }
                ]).map((item) => (
                  <div key={item.action} className="space-y-1">
                    <div className="flex justify-between text-xs font-mono">
                      <span className={`font-semibold ${
                        item.action === "LONG" ? "text-[#42A77A]" :
                        item.action === "SHORT" ? "text-[#C45D62]" :
                        item.action === "HEDGE" ? "text-[#B89655]" : "text-[#A7ADA8]"
                      }`}>
                        {item.action}
                      </span>
                      <div className="space-x-2 text-[#A7ADA8] tabular-nums">
                        <span>Q: {item.qValue > 0 ? `+${item.qValue}` : item.qValue}</span>
                        <span className="font-semibold text-[#F2F0E8]">{item.probPct}%</span>
                      </div>
                    </div>
                    <div className="w-full bg-white/[0.06] h-1.5 rounded-sm overflow-hidden">
                      <div
                        className={`h-full rounded-sm transition-all duration-500 ${
                          item.action === "LONG" ? "bg-[#42A77A]" :
                          item.action === "SHORT" ? "bg-[#C45D62]" :
                          item.action === "HEDGE" ? "bg-[#B89655]" : "bg-[#7D8782]"
                        }`}
                        style={{ width: `${item.probPct}%` }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            </div>

            {/* Neural Feature Drivers */}
            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-3">
              <div className="flex items-center justify-between border-b border-white/[0.065] pb-3">
                <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-1.5">
                  <Eye className="h-4 w-4 text-[#159570]" />
                  TOP NEURAL SIGNAL DRIVERS
                </span>
                <span className="text-[10px] font-mono text-[#68716C]">Feature Importance</span>
              </div>

              <div className="space-y-2 pt-1 font-sans">
                {(drlSignal?.topSignalDrivers || [
                  { feature: "Normalized Return Momentum", importancePct: 26.5 },
                  { feature: "RSI Divergence Vector (14)", importancePct: 22.1 },
                  { feature: "Order Book Imbalance (5-Level)", importancePct: 18.4 },
                  { feature: "GNN Contagion Spillover Risk", importancePct: 16.8 },
                  { feature: "Volatility Regime Z-Score", importancePct: 16.2 }
                ]).map((feat, idx) => (
                  <div key={feat.feature} className="flex items-center justify-between text-xs py-1 border-b border-white/[0.04] last:border-0">
                    <span className="text-[#A7ADA8] truncate max-w-[160px]">
                      {idx + 1}. {feat.feature}
                    </span>
                    <div className="flex items-center gap-2">
                      <div className="w-16 bg-white/[0.06] h-1.5 rounded-sm overflow-hidden">
                        <div className="bg-[#159570] h-full rounded-sm" style={{ width: `${feat.importancePct}%` }} />
                      </div>
                      <span className="font-semibold font-mono text-[#F2F0E8] w-10 text-right tabular-nums">{feat.importancePct}%</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Quant Copilot AI Trader Briefing & Execution Playbook */}
          <div className="bg-[#111614] border border-[#159570]/30 rounded-sm p-5 space-y-4 shadow-xl">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-white/[0.065] pb-3">
              <div className="flex items-center space-x-2.5">
                <div className="p-1.5 rounded-sm bg-[#159570]/15 text-[#42A77A] border border-[#159570]/30">
                  <Sparkles className="h-4 w-4" />
                </div>
                <div>
                  <h3 className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                    QUANT COPILOT AI TRADER BRIEFING &amp; PLAYBOOK
                  </h3>
                  <p className="text-[11px] text-[#A7ADA8] font-sans">
                    Plain-English policy translation: Conviction breakdown, execution guidelines &amp; risk invalidation.
                  </p>
                </div>
              </div>

              {/* Confidence Breakdown Pills */}
              <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                <div className="px-2 py-0.5 rounded-sm bg-[#0C100F] border border-white/[0.065] text-[#A7ADA8]">
                  Conviction: <strong className="text-[#42A77A]">{drlSignal?.confidenceBreakdown?.directionalConviction ?? drlSignal?.confidencePct ?? 68}%</strong>
                </div>
                <div className="px-2 py-0.5 rounded-sm bg-[#0C100F] border border-white/[0.065] text-[#A7ADA8]">
                  Model Certainty: <strong className="text-[#C8A96B]">{drlSignal?.confidenceBreakdown?.modelCertaintyPct ?? 82}%</strong>
                </div>
                <div className="px-2 py-0.5 rounded-sm bg-[#0C100F] border border-white/[0.065] text-[#A7ADA8]">
                  Upside: <strong className="text-[#42A77A]">+{drlSignal?.confidenceBreakdown?.upsidePotentialPct ?? 3.8}%</strong>
                </div>
                <div className="px-2 py-0.5 rounded-sm bg-[#0C100F] border border-white/[0.065] text-[#A7ADA8]">
                  Risk: <strong className="text-[#C45D62]">-{drlSignal?.confidenceBreakdown?.downsideRiskPct ?? 1.4}%</strong>
                </div>
              </div>
            </div>

            {/* AI Reasoning Narrative */}
            <div className="p-3.5 rounded-sm bg-[#0C100F] border border-white/[0.065] text-xs leading-relaxed font-sans text-[#F2F0E8] flex items-start gap-3">
              <Bot className="h-4 w-4 text-[#159570] shrink-0 mt-0.5" />
              <div>
                <span className="font-semibold text-[#42A77A] block mb-0.5 text-[11px] uppercase tracking-wider">
                  Model Decision Rationale:
                </span>
                <span className="text-[#D8DCDA]">
                  {drlSignal?.aiReasoning || `Actor-Critic policy favors a ${drlSignal?.recommendedAction || "LONG"} posture with ${drlSignal?.confidencePct || 68}% conviction. Neural feature attention confirms favorable risk-reward with high directional momentum.`}
                </span>
              </div>
            </div>

            {/* Actionable Execution Playbook Cards */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs font-sans">
              {/* Playbook 1: Trade Stance */}
              <div className="bg-[#0C100F] border border-white/[0.065] rounded-sm p-3 space-y-1">
                <span className="text-[10px] text-[#A7ADA8] uppercase font-medium block">
                  Actionable Stance
                </span>
                <div className="font-semibold text-[#42A77A] font-mono text-sm">
                  {drlSignal?.userPlaybook?.stance || (drlSignal?.recommendedAction === "LONG" ? "Momentum Long" : drlSignal?.recommendedAction === "SHORT" ? "Protective Short" : "Hedging Stance")}
                </div>
                <div className="text-[11px] text-[#68716C]">
                  R:R Ratio: <strong className="text-[#F2F0E8] font-mono">1 : {drlSignal?.userPlaybook?.riskRewardRatio ?? 2.4}</strong>
                </div>
              </div>

              {/* Playbook 2: Entry Zone */}
              <div className="bg-[#0C100F] border border-white/[0.065] rounded-sm p-3 space-y-1">
                <span className="text-[10px] text-[#A7ADA8] uppercase font-medium block">
                  Optimal Entry Zone
                </span>
                <div className="font-semibold text-[#F2F0E8] font-mono text-sm">
                  {drlSignal?.userPlaybook?.entryZone || (drlSignal?.currentPrice ? `₹${(drlSignal.currentPrice * 0.995).toFixed(2)} - ₹${(drlSignal.currentPrice * 1.002).toFixed(2)}` : "Current Market")}
                </div>
                <div className="text-[11px] text-[#68716C]">
                  Limit entry near support
                </div>
              </div>

              {/* Playbook 3: Targets */}
              <div className="bg-[#0C100F] border border-white/[0.065] rounded-sm p-3 space-y-1">
                <span className="text-[10px] text-[#A7ADA8] uppercase font-medium block">
                  Profit Milestones
                </span>
                <div className="font-semibold text-[#42A77A] font-mono text-sm">
                  T1: ₹{drlSignal?.userPlaybook?.targetMilestone1 ? drlSignal.userPlaybook.targetMilestone1.toLocaleString("en-IN") : (drlSignal?.suggestedTarget?.toLocaleString("en-IN") || "—")}
                </div>
                <div className="text-[11px] text-[#A7ADA8] font-mono">
                  T2: ₹{drlSignal?.userPlaybook?.targetMilestone2 ? drlSignal.userPlaybook.targetMilestone2.toLocaleString("en-IN") : "—"} (Runner)
                </div>
              </div>

              {/* Playbook 4: Invalidation & Sizing */}
              <div className="bg-[#0C100F] border border-white/[0.065] rounded-sm p-3 space-y-1">
                <span className="text-[10px] text-[#A7ADA8] uppercase font-medium block">
                  Invalidation &amp; Sizing
                </span>
                <div className="font-semibold text-[#C45D62] text-[11px] leading-tight truncate" title={drlSignal?.userPlaybook?.invalidationRule}>
                  {drlSignal?.userPlaybook?.invalidationRule || `Stop if bar closes < ₹${drlSignal?.suggestedStopLoss || "—"}`}
                </div>
                <div className="text-[11px] text-[#C8A96B] font-mono mt-0.5">
                  {drlSignal?.userPlaybook?.sizingAdvice || "Moderate Kelly Sizing"}
                </div>
              </div>
            </div>

            {/* Plain-English Metric Tooltip Banner */}
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 pt-1 border-t border-white/[0.04] text-[11px] font-sans text-[#A7ADA8]">
              <div className="flex items-start gap-2 bg-[#0C100F]/60 p-2 rounded-sm border border-white/[0.04]">
                <Info className="h-3.5 w-3.5 text-[#159570] shrink-0 mt-0.5" />
                <div>
                  <strong className="text-[#F2F0E8] block text-[10px] uppercase">Policy Entropy ({drlSignal?.policyEntropy || 0.45})</strong>
                  <span className="text-[#68716C] leading-tight block">
                    {drlSignal?.metricExplanations?.policyEntropy || "Quantifies model certainty. Lower entropy means the neural network is razor-focused on its trade decision."}
                  </span>
                </div>
              </div>

              <div className="flex items-start gap-2 bg-[#0C100F]/60 p-2 rounded-sm border border-white/[0.04]">
                <Info className="h-3.5 w-3.5 text-[#C8A96B] shrink-0 mt-0.5" />
                <div>
                  <strong className="text-[#F2F0E8] block text-[10px] uppercase">Critic State Value ({drlSignal?.stateValue || 1.42})</strong>
                  <span className="text-[#68716C] leading-tight block">
                    {drlSignal?.metricExplanations?.stateValue || "The expected cumulative return discounted over future holding periods evaluated by the critic network."}
                  </span>
                </div>
              </div>

              <div className="flex items-start gap-2 bg-[#0C100F]/60 p-2 rounded-sm border border-white/[0.04]">
                <Info className="h-3.5 w-3.5 text-[#42A77A] shrink-0 mt-0.5" />
                <div>
                  <strong className="text-[#F2F0E8] block text-[10px] uppercase">Kelly Position Factor ({drlSignal?.sizingFactor || 0.45})</strong>
                  <span className="text-[#68716C] leading-tight block">
                    {drlSignal?.metricExplanations?.sizingFactor || "Calculates mathematically optimal position sizing to compound capital while protecting from drawdown."}
                  </span>
                </div>
              </div>
            </div>
          </div>

          {/* Institutional Performance Metrics Banner */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-3.5 space-y-1 font-mono tabular-nums">
              <div className="text-[10px] font-sans font-semibold text-[#A7ADA8] uppercase tracking-wider">Sharpe Ratio</div>
              <div className="text-lg font-bold text-[#F2F0E8]">
                {backtestData ? backtestData.sharpeRatio : "--"}
              </div>
              <div className="text-[9px] text-[#68716C]">Benchmark: 1.00</div>
            </div>

            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-3.5 space-y-1 font-mono tabular-nums">
              <div className="text-[10px] font-sans font-semibold text-[#A7ADA8] uppercase tracking-wider">Alpha vs Index</div>
              <div className="text-lg font-bold text-[#42A77A]">
                {backtestData ? `${backtestData.alphaPct >= 0 ? "+" : ""}${backtestData.alphaPct}%` : "--"}
              </div>
              <div className="text-[9px] text-[#68716C]">Excess Return</div>
            </div>

            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-3.5 space-y-1 font-mono tabular-nums">
              <div className="text-[10px] font-sans font-semibold text-[#A7ADA8] uppercase tracking-wider">Max Drawdown</div>
              <div className="text-lg font-bold text-[#C45D62]">
                {backtestData ? `${backtestData.maxDrawdownPct}%` : "--"}
              </div>
              <div className="text-[9px] text-[#68716C]">Bench: {backtestData ? `${backtestData.benchmarkMaxDrawdownPct}%` : "--"}</div>
            </div>

            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-3.5 space-y-1 font-mono tabular-nums">
              <div className="text-[10px] font-sans font-semibold text-[#A7ADA8] uppercase tracking-wider">Win Rate</div>
              <div className="text-lg font-bold text-[#F2F0E8]">
                {backtestData ? `${backtestData.winRatePct}%` : "--"}
              </div>
              <div className="text-[9px] text-[#68716C]">Trades: {backtestData ? backtestData.totalTrades : "--"}</div>
            </div>

            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-3.5 space-y-1 font-mono tabular-nums">
              <div className="text-[10px] font-sans font-semibold text-[#A7ADA8] uppercase tracking-wider">Profit Factor</div>
              <div className="text-lg font-bold text-[#F2F0E8]">
                {backtestData ? `${backtestData.profitFactor}x` : "--"}
              </div>
              <div className="text-[9px] text-[#68716C]">Sortino: {backtestData ? backtestData.sortinoRatio : "--"}</div>
            </div>

            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-3.5 space-y-1 font-mono tabular-nums">
              <div className="text-[10px] font-sans font-semibold text-[#A7ADA8] uppercase tracking-wider">Agent Return</div>
              <div className="text-lg font-bold text-[#42A77A]">
                {backtestData ? `${backtestData.agentReturnPct >= 0 ? "+" : ""}${backtestData.agentReturnPct}%` : "--"}
              </div>
              <div className="text-[9px] text-[#68716C]">₹{backtestData?.finalAgentEquity?.toLocaleString("en-IN") || "--"}</div>
            </div>
          </div>

          {/* Interactive Equity Curve & Backtesting Simulation */}
          <div className="grid grid-cols-1 lg:grid-cols-4 gap-6">
            {/* Chart Area (3 cols) */}
            <div className="lg:col-span-3 bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-4">
              <div className="flex items-center justify-between border-b border-white/[0.065] pb-3">
                <div className="flex items-center space-x-3">
                  <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-2">
                    <TrendingUp className="h-4 w-4 text-[#159570]" />
                    CUMULATIVE EQUITY: DRL NEURAL AGENT VS BUY &amp; HOLD
                  </span>
                </div>
                <div className="flex items-center space-x-4 text-xs font-mono tabular-nums">
                  <div className="flex items-center space-x-1.5">
                    <div className="w-2.5 h-2.5 rounded-xs bg-[#42A77A]" />
                    <span className="text-[#42A77A] font-medium">DRL Agent (+{backtestData?.agentReturnPct || 24.5}%)</span>
                  </div>
                  <div className="flex items-center space-x-1.5">
                    <div className="w-2.5 h-0.5 bg-[#7D8782]" />
                    <span className="text-[#A7ADA8]">Buy &amp; Hold (+{backtestData?.benchmarkReturnPct || 11.2}%)</span>
                  </div>
                </div>
              </div>

              {/* SVG Equity Curve Chart */}
              <div className="relative w-full overflow-hidden bg-[#0C100F] p-2 rounded-sm border border-white/[0.065]">
                <svg
                  viewBox={`0 0 ${chartWidth} ${chartHeight}`}
                  className="w-full h-auto text-[#A7ADA8] select-none"
                >
                  {/* Grid Lines */}
                  {[0.25, 0.5, 0.75].map((pct, idx) => {
                    const y = padding.top + pct * (chartHeight - padding.top - padding.bottom);
                    const val = maxVal - pct * (maxVal - minVal);
                    return (
                      <g key={idx}>
                        <line
                          x1={padding.left}
                          y1={y}
                          x2={chartWidth - padding.right}
                          y2={y}
                          stroke="rgba(255,255,255,0.06)"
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

                  {/* Benchmark Line */}
                  <path
                    d={pathBench}
                    fill="none"
                    stroke="#7D8782"
                    strokeWidth="1.5"
                    strokeDasharray="4 3"
                  />

                  {/* DRL Agent Line */}
                  <path
                    d={pathAgent}
                    fill="none"
                    stroke="#42A77A"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />

                  {/* Highlight Nodes */}
                  {equityPoints.length > 0 && (
                    <circle
                      cx={chartWidth - padding.right}
                      cy={chartHeight - padding.bottom - ((equityPoints[equityPoints.length - 1].agentEquity - minVal) / (maxVal - minVal || 1)) * (chartHeight - padding.top - padding.bottom)}
                      r="3.5"
                      fill="#42A77A"
                      stroke="#0C100F"
                      strokeWidth="2"
                    />
                  )}
                </svg>
              </div>
            </div>

            {/* Backtesting Parameter Controls (1 col) */}
            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-4">
              <div className="flex items-center space-x-2 border-b border-white/[0.065] pb-3">
                <Sliders className="h-4 w-4 text-[#159570]" />
                <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                  SIMULATION PARAMETERS
                </span>
              </div>

              <div className="space-y-4 text-xs font-mono">
                <div className="space-y-1.5">
                  <div className="flex justify-between text-[#A7ADA8] font-sans">
                    <span>Initial Capital:</span>
                    <span className="font-semibold text-[#F2F0E8] font-mono tabular-nums">₹{capital.toLocaleString("en-IN")}</span>
                  </div>
                  <input
                    type="range"
                    min="25000"
                    max="1000000"
                    step="25000"
                    value={capital}
                    onChange={(e) => setCapital(Number(e.target.value))}
                    className="w-full accent-[#159570] bg-[#0C100F] cursor-pointer"
                  />
                </div>

                <div className="space-y-1.5">
                  <div className="flex justify-between text-[#A7ADA8] font-sans">
                    <span>Leverage:</span>
                    <span className="font-semibold text-[#F2F0E8] font-mono">{leverage}x</span>
                  </div>
                  <div className="grid grid-cols-4 gap-1.5">
                    {[1.0, 2.0, 3.0, 5.0].map((l) => (
                      <button
                        key={l}
                        onClick={() => setLeverage(l)}
                        className={`py-1.5 text-center rounded-sm border font-medium transition-colors ${
                          leverage === l
                            ? "bg-[#159570]/15 text-[#42A77A] border-[#159570]/30"
                            : "bg-[#0C100F] text-[#A7ADA8] border-white/[0.065] hover:text-[#F2F0E8]"
                        }`}
                      >
                        {l}x
                      </button>
                    ))}
                  </div>
                </div>

                <div className="space-y-1.5">
                  <div className="text-[#A7ADA8] font-sans">Risk Profile / Policy:</div>
                  <div className="space-y-1 font-sans">
                    {(["CONSERVATIVE", "BALANCED", "AGGRESSIVE"] as const).map((mode) => (
                      <button
                        key={mode}
                        onClick={() => setRiskProfile(mode)}
                        className={`w-full text-left px-3 py-2 rounded-sm border text-xs font-medium transition-all ${
                          riskProfile === mode
                            ? "bg-[#159570]/15 text-[#42A77A] border-[#159570]/30"
                            : "bg-[#0C100F] text-[#A7ADA8] border-white/[0.065] hover:text-[#F2F0E8]"
                        }`}
                      >
                        {mode}
                      </button>
                    ))}
                  </div>
                </div>

                <button
                  onClick={handleRunBacktest}
                  disabled={isLoading}
                  className="w-full flex items-center justify-center gap-2 bg-[#159570] hover:bg-[#0E6B50] text-[#F2F0E8] font-sans text-xs font-semibold uppercase tracking-wider py-2.5 rounded-sm transition-colors disabled:opacity-50"
                >
                  <Zap className="h-4 w-4" />
                  <span>{isLoading ? "Simulating Agent..." : "Run Neural Backtest"}</span>
                </button>
              </div>
            </div>
          </div>

          {/* Algorithmic Simulated Execution Trade Log */}
          <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-4">
            <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-2 border-b border-white/[0.065] pb-3">
              <div className="flex items-center space-x-2">
                <Timer className="h-4 w-4 text-[#159570]" />
                <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                  ALGORITHMIC SIMULATED TRADE EXECUTION LOG
                </span>
                <span className="text-[10px] font-mono text-[#A7ADA8] bg-[#161C19] px-2 py-0.5 rounded-sm border border-white/[0.065]">
                  {backtestData?.executionLatencyMs ? `${backtestData.executionLatencyMs.toFixed(2)} ms latency` : "< 3.5 ms"}
                </span>
              </div>
              <div className="text-xs font-mono text-[#A7ADA8]">
                Executed Trades: <span className="font-semibold text-[#F2F0E8]">{backtestData?.simulatedTrades?.length || 0}</span> | Win Rate: <span className="font-semibold text-[#42A77A]">{backtestData?.winRatePct || 65.5}%</span>
              </div>
            </div>

            <div className="overflow-x-auto border border-white/[0.065] rounded-sm bg-[#0C100F]/60">
              <table className="w-full text-left text-xs font-sans">
                <thead className="bg-[#0C100F] text-[#A7ADA8] border-b border-white/[0.065] text-[10px] uppercase font-semibold">
                  <tr>
                    <th className="py-2.5 px-3">Trade ID</th>
                    <th className="py-2.5 px-3">Action</th>
                    <th className="py-2.5 px-3">Entry Step / Price</th>
                    <th className="py-2.5 px-3">Exit Step / Price</th>
                    <th className="py-2.5 px-3">Return (%)</th>
                    <th className="py-2.5 px-3">Simulated P&amp;L</th>
                    <th className="py-2.5 px-3 text-right">Execution Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.04] font-mono tabular-nums">
                  {(backtestData?.simulatedTrades && backtestData.simulatedTrades.length > 0) ? (
                    backtestData.simulatedTrades.map((t) => {
                      const isProfitable = t.pnl >= 0;
                      return (
                        <tr key={t.tradeId} className="hover:bg-[#161C19] transition-colors">
                          <td className="py-2.5 px-3 font-semibold text-[#F2F0E8]">#{t.tradeId}</td>
                          <td className="py-2.5 px-3">
                            <span className={`px-2 py-0.5 rounded-sm text-[10px] font-semibold ${
                              t.action === "LONG" ? "bg-[#159570]/15 text-[#42A77A] border border-[#159570]/30" :
                              t.action === "SHORT" ? "bg-[#C45D62]/10 text-[#C45D62] border border-[#C45D62]/25" :
                              "bg-[#B89655]/15 text-[#B89655] border border-[#B89655]/30"
                            }`}>
                              {t.action}
                            </span>
                          </td>
                          <td className="py-2.5 px-3 text-[#A7ADA8]">
                            <span className="text-[#68716C] mr-1.5 font-normal">t+{t.entryStep}</span>
                            ₹{t.entryPrice.toLocaleString("en-IN")}
                          </td>
                          <td className="py-2.5 px-3 text-[#A7ADA8]">
                            <span className="text-[#68716C] mr-1.5 font-normal">t+{t.exitStep}</span>
                            ₹{t.exitPrice.toLocaleString("en-IN")}
                          </td>
                          <td className={`py-2.5 px-3 font-semibold flex items-center gap-1 ${isProfitable ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                            {isProfitable ? <ArrowUpRight className="h-3.5 w-3.5" /> : <ArrowDownRight className="h-3.5 w-3.5" />}
                            {t.returnPct > 0 ? `+${t.returnPct.toFixed(2)}` : t.returnPct.toFixed(2)}%
                          </td>
                          <td className={`py-2.5 px-3 font-semibold ${isProfitable ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                            {isProfitable ? `+₹${Math.round(t.pnl).toLocaleString("en-IN")}` : `-₹${Math.round(Math.abs(t.pnl)).toLocaleString("en-IN")}`}
                          </td>
                          <td className="py-2.5 px-3 text-right">
                            <span className="px-2 py-0.5 rounded-sm text-[9px] font-medium bg-[#161C19] text-[#A7ADA8] border border-white/[0.065]">
                              {t.status}
                            </span>
                          </td>
                        </tr>
                      );
                    })
                  ) : (
                    <tr>
                      <td colSpan={7} className="text-center py-6 text-[#68716C] font-sans">
                        No simulated trade logs available for this symbol. Run backtest to populate.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : (
        /* Temporal Attention Forecaster View */
        <div className="space-y-6">
          {/* Multi-Horizon Control Strip */}
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 bg-[#111614] border border-white/[0.065] p-3.5 rounded-sm">
            <div className="flex items-center space-x-2">
              <Compass className="h-4 w-4 text-[#159570]" />
              <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                Multi-Horizon Neural Projection Scope
              </span>
              <span className="text-[10px] font-mono text-[#A7ADA8] bg-[#161C19] px-2 py-0.5 rounded-sm border border-white/[0.065]">
                Horizon T={selectedHorizon} Trading Days
              </span>
            </div>

            <div className="flex items-center gap-1.5 bg-[#0C100F] p-1 rounded-sm border border-white/[0.065]">
              <span className="text-[10px] font-sans font-semibold text-[#68716C] px-2 uppercase">Forecast Horizon:</span>
              {[30, 60, 90].map((h) => (
                <button
                  key={h}
                  onClick={() => setSelectedHorizon(h as 30 | 60 | 90)}
                  className={`px-3 py-1 text-xs font-mono rounded-xs transition-colors ${
                    selectedHorizon === h
                      ? "bg-[#159570] text-[#F2F0E8] font-bold shadow-sm"
                      : "text-[#A7ADA8] hover:text-[#F2F0E8] hover:bg-white/[0.04]"
                  }`}
                >
                  {h} Days
                </button>
              ))}
            </div>
          </div>

          {/* Dedicated 30, 60 & 90 Days Milestone Forecast Cards */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {/* 30-Day Milestone */}
            {(() => {
              const m30 = forecastData?.horizon_30d || forecastData?.multiHorizonForecast?.horizon_30d;
              const curP = forecastData?.currentPrice || 1000;
              const predP = m30?.predictedPrice || curP * 1.025;
              const retPct = m30?.expectedReturnPct ?? 2.5;
              const isBull = retPct >= 0;
              return (
                <div className={`bg-[#111614] border rounded-sm p-4 space-y-2.5 transition-all ${
                  selectedHorizon === 30 ? "border-[#159570] shadow-md shadow-[#159570]/10" : "border-white/[0.065]"
                }`}>
                  <div className="flex items-center justify-between border-b border-white/[0.065] pb-2">
                    <div className="flex items-center gap-1.5">
                      <Target className="h-4 w-4 text-[#159570]" />
                      <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                        30-Day Milestone
                      </span>
                    </div>
                    <span className="text-[10px] font-mono px-2 py-0.5 rounded-sm bg-[#161C19] text-[#A7ADA8] border border-white/[0.065]">
                      {m30?.targetDate || "30 Days Forward"}
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between font-mono">
                    <div>
                      <span className="text-[10px] text-[#68716C] block uppercase font-sans">Target Price</span>
                      <span className="text-xl font-bold text-[#F2F0E8] tabular-nums">
                        ₹{predP.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                      </span>
                    </div>
                    <div className="text-right">
                      <span className="text-[10px] text-[#68716C] block uppercase font-sans">Expected Return</span>
                      <span className={`text-sm font-semibold flex items-center justify-end gap-0.5 ${isBull ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                        {isBull ? <ArrowUpRight className="h-3.5 w-3.5" /> : <ArrowDownRight className="h-3.5 w-3.5" />}
                        {isBull ? "+" : ""}{retPct.toFixed(2)}%
                      </span>
                    </div>
                  </div>
                  <div className="space-y-1 pt-1 border-t border-white/[0.04] text-[11px] font-mono">
                    <div className="flex justify-between text-[#A7ADA8]">
                      <span className="font-sans text-[#68716C]">80% Quantile Corridor:</span>
                      <span>₹{(m30?.lower80 ?? predP * 0.97).toFixed(1)} – ₹{(m30?.upper80 ?? predP * 1.03).toFixed(1)}</span>
                    </div>
                    <div className="flex justify-between text-[#A7ADA8]">
                      <span className="font-sans text-[#68716C]">95% Quantile Corridor:</span>
                      <span>₹{(m30?.lower95 ?? predP * 0.94).toFixed(1)} – ₹{(m30?.upper95 ?? predP * 1.06).toFixed(1)}</span>
                    </div>
                  </div>
                </div>
              );
            })()}

            {/* 60-Day Milestone */}
            {(() => {
              const m60 = forecastData?.horizon_60d || forecastData?.multiHorizonForecast?.horizon_60d;
              const curP = forecastData?.currentPrice || 1000;
              const predP = m60?.predictedPrice || curP * 1.05;
              const retPct = m60?.expectedReturnPct ?? 5.0;
              const isBull = retPct >= 0;
              return (
                <div className={`bg-[#111614] border rounded-sm p-4 space-y-2.5 transition-all ${
                  selectedHorizon === 60 ? "border-[#C8A96B] shadow-md shadow-[#C8A96B]/10" : "border-white/[0.065]"
                }`}>
                  <div className="flex items-center justify-between border-b border-white/[0.065] pb-2">
                    <div className="flex items-center gap-1.5">
                      <Target className="h-4 w-4 text-[#C8A96B]" />
                      <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                        60-Day Milestone
                      </span>
                    </div>
                    <span className="text-[10px] font-mono px-2 py-0.5 rounded-sm bg-[#161C19] text-[#A7ADA8] border border-white/[0.065]">
                      {m60?.targetDate || "60 Days Forward"}
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between font-mono">
                    <div>
                      <span className="text-[10px] text-[#68716C] block uppercase font-sans">Target Price</span>
                      <span className="text-xl font-bold text-[#F2F0E8] tabular-nums">
                        ₹{predP.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                      </span>
                    </div>
                    <div className="text-right">
                      <span className="text-[10px] text-[#68716C] block uppercase font-sans">Expected Return</span>
                      <span className={`text-sm font-semibold flex items-center justify-end gap-0.5 ${isBull ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                        {isBull ? <ArrowUpRight className="h-3.5 w-3.5" /> : <ArrowDownRight className="h-3.5 w-3.5" />}
                        {isBull ? "+" : ""}{retPct.toFixed(2)}%
                      </span>
                    </div>
                  </div>
                  <div className="space-y-1 pt-1 border-t border-white/[0.04] text-[11px] font-mono">
                    <div className="flex justify-between text-[#A7ADA8]">
                      <span className="font-sans text-[#68716C]">80% Quantile Corridor:</span>
                      <span>₹{(m60?.lower80 ?? predP * 0.95).toFixed(1)} – ₹{(m60?.upper80 ?? predP * 1.05).toFixed(1)}</span>
                    </div>
                    <div className="flex justify-between text-[#A7ADA8]">
                      <span className="font-sans text-[#68716C]">95% Quantile Corridor:</span>
                      <span>₹{(m60?.lower95 ?? predP * 0.91).toFixed(1)} – ₹{(m60?.upper95 ?? predP * 1.09).toFixed(1)}</span>
                    </div>
                  </div>
                </div>
              );
            })()}

            {/* 90-Day Milestone */}
            {(() => {
              const m90 = forecastData?.horizon_90d || forecastData?.multiHorizonForecast?.horizon_90d;
              const curP = forecastData?.currentPrice || 1000;
              const predP = m90?.predictedPrice || curP * 1.08;
              const retPct = m90?.expectedReturnPct ?? 8.0;
              const isBull = retPct >= 0;
              return (
                <div className={`bg-[#111614] border rounded-sm p-4 space-y-2.5 transition-all ${
                  selectedHorizon === 90 ? "border-[#42A77A] shadow-md shadow-[#42A77A]/10" : "border-white/[0.065]"
                }`}>
                  <div className="flex items-center justify-between border-b border-white/[0.065] pb-2">
                    <div className="flex items-center gap-1.5">
                      <Target className="h-4 w-4 text-[#42A77A]" />
                      <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                        90-Day Milestone
                      </span>
                    </div>
                    <span className="text-[10px] font-mono px-2 py-0.5 rounded-sm bg-[#161C19] text-[#A7ADA8] border border-white/[0.065]">
                      {m90?.targetDate || "90 Days Forward"}
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between font-mono">
                    <div>
                      <span className="text-[10px] text-[#68716C] block uppercase font-sans">Target Price</span>
                      <span className="text-xl font-bold text-[#F2F0E8] tabular-nums">
                        ₹{predP.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                      </span>
                    </div>
                    <div className="text-right">
                      <span className="text-[10px] text-[#68716C] block uppercase font-sans">Expected Return</span>
                      <span className={`text-sm font-semibold flex items-center justify-end gap-0.5 ${isBull ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                        {isBull ? <ArrowUpRight className="h-3.5 w-3.5" /> : <ArrowDownRight className="h-3.5 w-3.5" />}
                        {isBull ? "+" : ""}{retPct.toFixed(2)}%
                      </span>
                    </div>
                  </div>
                  <div className="space-y-1 pt-1 border-t border-white/[0.04] text-[11px] font-mono">
                    <div className="flex justify-between text-[#A7ADA8]">
                      <span className="font-sans text-[#68716C]">80% Quantile Corridor:</span>
                      <span>₹{(m90?.lower80 ?? predP * 0.93).toFixed(1)} – ₹{(m90?.upper80 ?? predP * 1.07).toFixed(1)}</span>
                    </div>
                    <div className="flex justify-between text-[#A7ADA8]">
                      <span className="font-sans text-[#68716C]">95% Quantile Corridor:</span>
                      <span>₹{(m90?.lower95 ?? predP * 0.88).toFixed(1)} – ₹{(m90?.upper95 ?? predP * 1.12).toFixed(1)}</span>
                    </div>
                  </div>
                </div>
              );
            })()}
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            {/* Forecast Summary Card */}
            <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-4">
              <div className="flex items-center justify-between border-b border-white/[0.065] pb-3">
                <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-1.5">
                  <Layers className="h-4 w-4 text-[#159570]" />
                  QUANTILE HORIZON SUMMARY
                </span>
                <span className="text-[10px] font-mono text-[#68716C]">t+1 to t+{forecastData?.horizonBars || selectedHorizon}</span>
              </div>

              <div className="space-y-3 font-mono">
                <div className="flex justify-between items-center text-xs">
                  <span className="text-[#A7ADA8] font-sans">Dominant Trend:</span>
                  <span className={`px-2 py-0.5 rounded-sm text-xs font-semibold ${
                    forecastData?.dominantTrend === "BULLISH" ? "bg-[#159570]/15 text-[#42A77A] border border-[#159570]/30" :
                    forecastData?.dominantTrend === "BEARISH" ? "bg-[#C45D62]/10 text-[#C45D62] border border-[#C45D62]/25" :
                    "bg-[#161C19] text-[#A7ADA8] border border-white/[0.065]"
                  }`}>
                    {forecastData?.dominantTrend || "BULLISH"}
                  </span>
                </div>

                <div className="flex justify-between items-center text-xs">
                  <span className="text-[#A7ADA8] font-sans">Neural Trend Confidence:</span>
                  <span className="font-semibold text-[#C8A96B] tabular-nums">{forecastData?.trendConfidence || 74.2}%</span>
                </div>

                <div className="flex justify-between items-center text-xs">
                  <span className="text-[#A7ADA8] font-sans">Expected {forecastData?.horizonBars || selectedHorizon}-Day Drift:</span>
                  <span className="font-semibold text-[#42A77A] tabular-nums">+{forecastData?.expectedDriftPct || 2.5}%</span>
                </div>

                <div className="flex justify-between items-center text-xs">
                  <span className="text-[#A7ADA8] font-sans">Volatility Envelope:</span>
                  <span className="font-semibold text-[#B89655] tabular-nums">±{forecastData?.volatilityEnvelopePct || 4.8}%</span>
                </div>
              </div>
            </div>

            {/* Feature Attention Breakdown */}
            <div className="lg:col-span-2 bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-3">
              <div className="flex items-center justify-between border-b border-white/[0.065] pb-3">
                <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-1.5">
                  <Crosshair className="h-4 w-4 text-[#159570]" />
                  TEMPORAL SELF-ATTENTION WEIGHTS
                </span>
                <span className="text-[10px] font-mono text-[#68716C]">Multi-Head Attention</span>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                {(forecastData?.featureImportance || [
                  { feature: "Price Momentum", weight: 0.284, importancePct: 28.4 },
                  { feature: "RSI Divergence", weight: 0.216, importancePct: 21.6 },
                  { feature: "Volume Z-Score", weight: 0.185, importancePct: 18.5 },
                  { feature: "GNN Contagion Weight", weight: 0.162, importancePct: 16.2 }
                ]).map((feat) => (
                  <div key={feat.feature} className="bg-[#0C100F] border border-white/[0.065] rounded-sm p-3 space-y-1.5">
                    <div className="flex justify-between text-xs font-sans">
                      <span className="text-[#A7ADA8]">{feat.feature}</span>
                      <span className="font-semibold font-mono text-[#F2F0E8] tabular-nums">{feat.importancePct}%</span>
                    </div>
                    <div className="w-full bg-white/[0.06] h-1.5 rounded-sm overflow-hidden">
                      <div className="bg-[#159570] h-full rounded-sm" style={{ width: `${feat.importancePct}%` }} />
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Quant Copilot Scenario Breakdown & Trader Playbook Card */}
          <div className="bg-[#111614] border border-[#159570]/30 rounded-sm p-5 space-y-4 shadow-xl">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-white/[0.065] pb-3">
              <div className="flex items-center space-x-2.5">
                <div className="p-1.5 rounded-sm bg-[#159570]/15 text-[#42A77A] border border-[#159570]/30">
                  <Sparkles className="h-4 w-4" />
                </div>
                <div>
                  <h3 className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                    QUANT COPILOT SCENARIO SYNTHESIS &amp; TRADER PLAYBOOK
                  </h3>
                  <p className="text-[11px] text-[#A7ADA8] font-sans">
                    Multi-horizon quantile projection: 3 distinct probability paths translated into trade action.
                  </p>
                </div>
              </div>

              {/* Invalidation Level Badge */}
              <div className="px-3 py-1 rounded-sm bg-[#0C100F] border border-white/[0.065] font-mono text-xs">
                <span className="text-[#A7ADA8]">Model Invalidation Level: </span>
                <span className="font-semibold text-[#C45D62]">
                  ₹{forecastData?.invalidationLevel ? forecastData.invalidationLevel.toLocaleString("en-IN", { minimumFractionDigits: 2 }) : (forecastData?.currentPrice ? (forecastData.currentPrice * 0.965).toFixed(2) : "—")}
                </span>
              </div>
            </div>

            {/* AI Narrative & Trader Takeaway */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs font-sans">
              <div className="p-3.5 rounded-sm bg-[#0C100F] border border-white/[0.065] space-y-1">
                <span className="font-semibold text-[#42A77A] text-[11px] uppercase tracking-wider flex items-center gap-1.5">
                  <BrainCircuit className="h-3.5 w-3.5 text-[#159570]" />
                  Attention Model Forecast Narrative
                </span>
                <p className="text-[#D8DCDA] leading-relaxed">
                  {forecastData?.forecastNarrative || `Temporal self-attention layers detect ${forecastData?.dominantTrend || "BULLISH"} momentum persistence across the 20-bar horizon, supported by strong volume z-score and price drift vectors.`}
                </p>
              </div>

              <div className="p-3.5 rounded-sm bg-[#0C100F] border border-[#159570]/20 space-y-1">
                <span className="font-semibold text-[#C8A96B] text-[11px] uppercase tracking-wider flex items-center gap-1.5">
                  <Lightbulb className="h-3.5 w-3.5 text-[#C8A96B]" />
                  Quant Copilot Trader Action Takeaway
                </span>
                <p className="text-[#D8DCDA] leading-relaxed">
                  {forecastData?.traderTakeaway || `Trader Action: Favor pullback entries near support with trailing stops. If price breaks below the invalidation level, exit to preserve capital.`}
                </p>
              </div>
            </div>

            {/* 3-Scenario Probability Breakdown Cards */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 font-sans">
              {/* Scenario 1: Best Case (95% CI Ceiling) */}
              <div className="bg-[#0C100F] border border-[#159570]/30 rounded-sm p-3.5 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[10px] text-[#42A77A] font-semibold uppercase tracking-wider">
                    Best-Case (95% CI Ceiling)
                  </span>
                  <span className="text-[10px] font-mono bg-[#159570]/15 text-[#42A77A] px-1.5 py-0.5 rounded-sm border border-[#159570]/30">
                    5% Prob Tail
                  </span>
                </div>
                <div className="flex items-baseline space-x-2 font-mono">
                  <span className="text-lg font-bold text-[#42A77A] tabular-nums">
                    ₹{forecastData?.scenarioBreakdown?.bestCase?.targetPrice?.toLocaleString("en-IN", { minimumFractionDigits: 2 }) || (forecastData?.currentPrice ? (forecastData.currentPrice * 1.055).toFixed(2) : "—")}
                  </span>
                  <span className="text-xs text-[#42A77A] font-semibold">
                    +{forecastData?.scenarioBreakdown?.bestCase?.returnPct ?? 5.5}%
                  </span>
                </div>
                <p className="text-[11px] text-[#A7ADA8] leading-tight">
                  {forecastData?.scenarioBreakdown?.bestCase?.label || "Bullish breakout acceleration over 20 periods."}
                </p>
              </div>

              {/* Scenario 2: Base Case (Median Expected Path) */}
              <div className="bg-[#0C100F] border border-white/[0.08] rounded-sm p-3.5 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[10px] text-[#C8A96B] font-semibold uppercase tracking-wider">
                    Base-Case (Median Path)
                  </span>
                  <span className="text-[10px] font-mono bg-[#161C19] text-[#A7ADA8] px-1.5 py-0.5 rounded-sm border border-white/[0.065]">
                    50% Quantile
                  </span>
                </div>
                <div className="flex items-baseline space-x-2 font-mono">
                  <span className="text-lg font-bold text-[#F2F0E8] tabular-nums">
                    ₹{forecastData?.scenarioBreakdown?.baseCase?.targetPrice?.toLocaleString("en-IN", { minimumFractionDigits: 2 }) || (forecastData?.currentPrice ? (forecastData.currentPrice * 1.025).toFixed(2) : "—")}
                  </span>
                  <span className="text-xs text-[#42A77A] font-semibold">
                    +{forecastData?.scenarioBreakdown?.baseCase?.returnPct ?? 2.5}%
                  </span>
                </div>
                <p className="text-[11px] text-[#A7ADA8] leading-tight">
                  {forecastData?.scenarioBreakdown?.baseCase?.label || "Projected central drift trajectory based on current price momentum."}
                </p>
              </div>

              {/* Scenario 3: Worst Case (95% CI Downside Floor) */}
              <div className="bg-[#0C100F] border border-[#C45D62]/30 rounded-sm p-3.5 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[10px] text-[#C45D62] font-semibold uppercase tracking-wider">
                    Worst-Case (Downside Floor)
                  </span>
                  <span className="text-[10px] font-mono bg-[#C45D62]/10 text-[#C45D62] px-1.5 py-0.5 rounded-sm border border-[#C45D62]/25">
                    Stop Boundary
                  </span>
                </div>
                <div className="flex items-baseline space-x-2 font-mono">
                  <span className="text-lg font-bold text-[#C45D62] tabular-nums">
                    ₹{forecastData?.scenarioBreakdown?.worstCase?.floorPrice?.toLocaleString("en-IN", { minimumFractionDigits: 2 }) || (forecastData?.currentPrice ? (forecastData.currentPrice * 0.965).toFixed(2) : "—")}
                  </span>
                  <span className="text-xs text-[#C45D62] font-semibold">
                    -{forecastData?.scenarioBreakdown?.worstCase?.drawdownPct ?? 3.5}%
                  </span>
                </div>
                <p className="text-[11px] text-[#A7ADA8] leading-tight">
                  {forecastData?.scenarioBreakdown?.worstCase?.label || "Downside invalidation risk floor; model trend thesis invalidates here."}
                </p>
              </div>
            </div>
          </div>

          {/* Probabilistic Quantile Fan Chart (Cone of Uncertainty) */}
          <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-4">
            <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-2 border-b border-white/[0.065] pb-3">
              <div className="flex items-center space-x-2">
                <Compass className="h-4 w-4 text-[#159570]" />
                <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider">
                  MULTI-HORIZON PROBABILISTIC CONE OF UNCERTAINTY (QUANTILE FAN)
                </span>
                <span className="text-[10px] font-mono text-[#A7ADA8] bg-[#161C19] px-2 py-0.5 rounded-sm border border-white/[0.065]">
                  Attention {forecastData?.horizonBars || selectedHorizon}-Step Horizon
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-3 text-xs font-sans">
                <div className="flex items-center gap-1.5">
                  <div className="w-2.5 h-2.5 rounded-xs bg-[#159570]/15 border border-[#159570]/30" />
                  <span className="text-[#A7ADA8]">95% Envelope</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <div className="w-2.5 h-2.5 rounded-xs bg-[#159570]/25 border border-[#159570]/50" />
                  <span className="text-[#A7ADA8]">80% Envelope</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <div className="w-2.5 h-0.5 bg-[#42A77A]" />
                  <span className="text-[#42A77A] font-medium">Median Path</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <div className="w-2.5 h-0.5 bg-[#42A77A] border-dashed" />
                  <span className="text-[#42A77A]">Bull Drift</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <div className="w-2.5 h-0.5 bg-[#C45D62] border-dashed" />
                  <span className="text-[#C45D62]">Bear Drift</span>
                </div>
              </div>
            </div>

            {/* SVG Quantile Fan Chart */}
            <div className="relative w-full overflow-hidden bg-[#0C100F] p-2 rounded-sm border border-white/[0.065]">
              <svg
                viewBox={`0 0 ${fanWidth} ${fanHeight}`}
                className="w-full h-auto text-[#A7ADA8] select-none"
              >
                <defs>
                  <linearGradient id="fanGrad95" x1="0%" y1="0%" x2="100%" y2="0%">
                    <stop offset="0%" stopColor="#159570" stopOpacity="0.08" />
                    <stop offset="100%" stopColor="#0E6B50" stopOpacity="0.16" />
                  </linearGradient>
                  <linearGradient id="fanGrad80" x1="0%" y1="0%" x2="100%" y2="0%">
                    <stop offset="0%" stopColor="#159570" stopOpacity="0.20" />
                    <stop offset="100%" stopColor="#0E6B50" stopOpacity="0.32" />
                  </linearGradient>
                </defs>

                {/* Horizontal Grid Lines */}
                {[0.2, 0.4, 0.6, 0.8].map((pct, idx) => {
                  const y = fanPadding.top + pct * (fanHeight - fanPadding.top - fanPadding.bottom);
                  const val = maxFanVal - pct * (maxFanVal - minFanVal);
                  return (
                    <g key={idx}>
                      <line
                        x1={fanPadding.left}
                        y1={y}
                        x2={fanWidth - fanPadding.right}
                        y2={y}
                        stroke="rgba(255,255,255,0.06)"
                        strokeDasharray="4 4"
                        strokeWidth="1"
                      />
                      <text
                        x={fanPadding.left - 8}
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

                {/* 95% Confidence Fan Polygon */}
                {polygon95 && (
                  <polygon
                    points={polygon95}
                    fill="url(#fanGrad95)"
                    stroke="#159570"
                    strokeWidth="0.8"
                    strokeOpacity="0.25"
                  />
                )}

                {/* 80% Confidence Fan Polygon */}
                {polygon80 && (
                  <polygon
                    points={polygon80}
                    fill="url(#fanGrad80)"
                    stroke="#159570"
                    strokeWidth="1"
                    strokeOpacity="0.4"
                  />
                )}

                {/* Bullish Drift Path */}
                <path
                  d={pathBullish}
                  fill="none"
                  stroke="#42A77A"
                  strokeWidth="1.5"
                  strokeDasharray="4 3"
                  strokeOpacity="0.75"
                />

                {/* Bearish Drift Path */}
                <path
                  d={pathBearish}
                  fill="none"
                  stroke="#C45D62"
                  strokeWidth="1.5"
                  strokeDasharray="4 3"
                  strokeOpacity="0.75"
                />

                {/* Median Forecast Trajectory */}
                <path
                  d={pathMedian}
                  fill="none"
                  stroke="#42A77A"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />

                {/* Horizon Step Labels on X-axis */}
                {fanPoints.filter((_, idx) => idx % 4 === 0 || idx === fanPoints.length - 1).map((pt, idx) => (
                  <text
                    key={idx}
                    x={pt.x}
                    y={fanHeight - 8}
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
                    r={hoveredForecastIndex === idx ? 4.5 : 2}
                    fill="#42A77A"
                    stroke="#0C100F"
                    strokeWidth={hoveredForecastIndex === idx ? 2 : 1}
                    className="cursor-pointer transition-all duration-200"
                    onMouseEnter={() => setHoveredForecastIndex(idx)}
                    onMouseLeave={() => setHoveredForecastIndex(null)}
                  />
                ))}
              </svg>

              {/* Hover Info Tooltip */}
              {hoveredForecastIndex !== null && fanPoints[hoveredForecastIndex] && (
                <div 
                  className="absolute top-2 right-4 bg-[#161C19]/95 border border-white/[0.1] rounded-sm p-3 shadow-2xl text-xs font-mono pointer-events-none z-10 space-y-1"
                >
                  <div className="text-[#F2F0E8] font-semibold border-b border-white/[0.065] pb-1 flex justify-between gap-4 font-sans">
                    <span>Horizon t+{fanPoints[hoveredForecastIndex].data.step}</span>
                    <span className="text-[#A7ADA8] font-mono">{fanPoints[hoveredForecastIndex].data.timestamp}</span>
                  </div>
                  <div className="flex justify-between gap-4 text-[#F2F0E8] pt-0.5 tabular-nums">
                    <span className="font-sans text-[#A7ADA8]">Median Expected:</span>
                    <span className="font-semibold text-[#F2F0E8]">₹{fanPoints[hoveredForecastIndex].data.basePrice.toLocaleString("en-IN")}</span>
                  </div>
                  <div className="flex justify-between gap-4 text-[#A7ADA8] tabular-nums">
                    <span className="font-sans text-[#68716C]">80% CI:</span>
                    <span>₹{fanPoints[hoveredForecastIndex].data.lowerConfidence80.toLocaleString("en-IN")} – ₹{fanPoints[hoveredForecastIndex].data.upperConfidence80.toLocaleString("en-IN")}</span>
                  </div>
                  <div className="flex justify-between gap-4 text-[#A7ADA8] tabular-nums">
                    <span className="font-sans text-[#68716C]">95% CI:</span>
                    <span>₹{fanPoints[hoveredForecastIndex].data.lowerConfidence95.toLocaleString("en-IN")} – ₹{fanPoints[hoveredForecastIndex].data.upperConfidence95.toLocaleString("en-IN")}</span>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Forecast Points Table with 80% & 95% Confidence Intervals */}
          <div className="bg-[#111614] border border-white/[0.065] rounded-sm p-5 space-y-4">
            <div className="flex items-center justify-between border-b border-white/[0.065] pb-3">
              <span className="text-xs font-sans font-semibold text-[#F2F0E8] uppercase tracking-wider flex items-center gap-2">
                <BarChart3 className="h-4 w-4 text-[#159570]" />
                MULTI-HORIZON PROBABILISTIC TRAJECTORY TABLE
              </span>
              <span className="text-xs font-mono text-[#A7ADA8] tabular-nums">
                Current: ₹{forecastData?.currentPrice?.toLocaleString("en-IN")}
              </span>
            </div>

            <div className="overflow-x-auto border border-white/[0.065] rounded-sm bg-[#0C100F]/60">
              <table className="w-full text-left text-xs font-mono tabular-nums">
                <thead>
                  <tr className="bg-[#0C100F] text-[#A7ADA8] border-b border-white/[0.065] text-[10px] uppercase font-semibold font-sans">
                    <th className="py-2.5 px-3">Horizon Step</th>
                    <th className="py-2.5 px-3">Time Offset</th>
                    <th className="py-2.5 px-3">95% Lower</th>
                    <th className="py-2.5 px-3">80% Lower</th>
                    <th className="py-2.5 px-3 text-[#F2F0E8] font-semibold">Median Forecast</th>
                    <th className="py-2.5 px-3">80% Upper</th>
                    <th className="py-2.5 px-3">95% Upper</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.04]">
                  {(forecastData?.trajectory || []).slice(0, 20).map((pt) => (
                    <tr key={pt.step} className="hover:bg-[#161C19] transition-colors">
                      <td className="py-2.5 px-3 font-semibold text-[#F2F0E8]">t+{pt.step}</td>
                      <td className="py-2.5 px-3 text-[#68716C]">{pt.timestamp}</td>
                      <td className="py-2.5 px-3 text-[#C45D62]">₹{pt.lowerConfidence95?.toLocaleString("en-IN")}</td>
                      <td className="py-2.5 px-3 text-[#C45D62]/80">₹{pt.lowerConfidence80?.toLocaleString("en-IN")}</td>
                      <td className="py-2.5 px-3 font-semibold text-[#F2F0E8]">₹{pt.basePrice?.toLocaleString("en-IN")}</td>
                      <td className="py-2.5 px-3 text-[#42A77A]/80">₹{pt.upperConfidence80?.toLocaleString("en-IN")}</td>
                      <td className="py-2.5 px-3 text-[#42A77A]">₹{pt.upperConfidence95?.toLocaleString("en-IN")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  </div>
);
};


