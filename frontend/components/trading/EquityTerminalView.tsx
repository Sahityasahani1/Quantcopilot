"use client";

import React, { useEffect, useRef, useState, useMemo } from "react";
import { 
  createChart, 
  IChartApi, 
  ISeriesApi, 
  ColorType, 
  CandlestickData, 
  HistogramData,
  LineData,
  CrosshairMode,
  MouseEventParams
} from "lightweight-charts";
import { usePortfolioStore } from "../../store/usePortfolioStore";
import { 
  ChartType, 
  DrawingToolType, 
  ChartDrawingObject, 
  IndicatorConfig 
} from "../../types/trading";
import { 
  aggregateLiveTick,
  CandlePoint,
  computeAllIndicators, 
  computeHeikinAshi,
  formatChartTimeIST,
  SyncedIndicatorPoint, 
} from "../../lib/indicators";
import { getApiBaseUrl, getWsBaseUrl } from "../../lib/api";
import { 
  ChartToolbar, 
  ChartDrawingOverlay,
  IndicatorsSubPanel, 
  GrowwOverviewDrawer, 
  GoalMatcherDrawer, 
  OrderExecutionModal 
} from "./index";
import { 
  TrendingUp, 
  TrendingDown, 
  Activity, 
  Search, 
  Sliders, 
  Check, 
  ChevronDown, 
  Maximize2, 
  RefreshCw,
  CandlestickChart, 
  LineChart, 
  BarChart3, 
  Table, 
  Clock, 
  ShieldCheck, 
} from "lucide-react";

const NIFTY_EQUITIES = [
  { symbol: "RELIANCE", name: "Reliance Industries", sector: "Energy" },
  { symbol: "TCS", name: "Tata Consultancy Services", sector: "IT" },
  { symbol: "HDFCBANK", name: "HDFC Bank Ltd", sector: "Banking" },
  { symbol: "INFY", name: "Infosys Ltd", sector: "IT" },
  { symbol: "ICICIBANK", name: "ICICI Bank Ltd", sector: "Banking" },
  { symbol: "SBIN", name: "State Bank of India", sector: "Banking" },
  { symbol: "BHARTIARTL", name: "Bharti Airtel Ltd", sector: "Telecom" },
  { symbol: "ITC", name: "ITC Ltd", sector: "FMCG" },
  { symbol: "LT", name: "Larsen & Toubro Ltd", sector: "Infrastructure" },
  { symbol: "TATAMOTORS", name: "Tata Motors Ltd", sector: "Auto" }
];

export const EquityTerminalView: React.FC = () => {
  const { indianTickers, selectedFnoSymbol, setSelectedFnoSymbol } = usePortfolioStore();

  const initialSym =
    (selectedFnoSymbol || "RELIANCE")
      .replace("-EQ", "")
      .replace(/\s+\d+(?:\.\d+)?\s+(?:CE|PE|FUT)$/i, "")
      .trim() || "RELIANCE";
  const [symbol, setSymbol] = useState<string>(initialSym);
  const [timeframe, setTimeframe] = useState<"1m" | "5m" | "15m" | "1h" | "1D">("1D");
  const [chartType, setChartType] = useState<ChartType>("CANDLE");

  // Indicator Toggles
  const [indicators, setIndicators] = useState<IndicatorConfig>({
    ema9: true,
    ema20: true,
    ema50: false,
    ema200: true,
    bollingerBands: false,
    supertrend: false,
    vwap: false,
    rsi: true,
    macd: true,
    volumeProfile: false
  });
  const [showVolume, setShowVolume] = useState<boolean>(true);

  // Drawings & Tools
  const [activeTool, setActiveTool] = useState<DrawingToolType>("CURSOR");
  const [strokeColor, setStrokeColor] = useState<string>("#159570");
  const [strokeWidth, setStrokeWidth] = useState<number>(2);
  const [drawings, setDrawings] = useState<ChartDrawingObject[]>([]);

  // Modals & Drawers
  const [isOverviewOpen, setIsOverviewOpen] = useState(false);
  const [isGoalMatcherOpen, setIsGoalMatcherOpen] = useState(false);
  const [isOrderModalOpen, setIsOrderModalOpen] = useState(false);
  const [orderSide, setOrderSide] = useState<"BUY" | "SELL">("BUY");
  const [showDataTable, setShowDataTable] = useState(false);

  // UI Dropdowns
  const [showSymbolDropdown, setShowSymbolDropdown] = useState(false);
  const [symbolFilter, setSymbolFilter] = useState("");
  const [showChartTypeMenu, setShowChartTypeMenu] = useState(false);
  const [showIndicatorMenu, setShowIndicatorMenu] = useState(false);

  // Raw Candles & Synchronized Indicators Data
  const [rawCandles, setRawCandles] = useState<CandlePoint[]>([]);
  const [isLoadingHistory, setIsLoadingHistory] = useState<boolean>(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyReloadKey, setHistoryReloadKey] = useState<number>(0);
  const [livePrice, setLivePrice] = useState<number | null>(null);
  const [feedStatus, setFeedStatus] = useState<"CONNECTING" | "LIVE" | "STALE" | "RECONNECTING">("CONNECTING");
  const lastFeedTickRef = useRef<number>(0);
  const [syncedData, setSyncedData] = useState<SyncedIndicatorPoint[]>([]);
  const [timeMap, setTimeMap] = useState<Map<string | number, SyncedIndicatorPoint>>(new Map());
  const timeMapRef = useRef<Map<string | number, SyncedIndicatorPoint>>(new Map());

  // Active Crosshair Hover State
  const [hoveredPoint, setHoveredPoint] = useState<SyncedIndicatorPoint | null>(null);

  // Chart References
  const chartContainerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<any> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const latestCandleRef = useRef<CandlePoint | null>(null);
  const latestHaRef = useRef<CandlePoint | null>(null);
  const ema9SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema20SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema50SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema200SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const bbUpperSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const bbLowerSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const vwapSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const stSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);

  // Container dimensions
  const [chartDims, setChartDims] = useState<{ width: number; height: number }>({ width: 1000, height: 450 });

  // Latest point fallback
  const latestPoint = useMemo(() => {
    return syncedData.length > 0 ? syncedData[syncedData.length - 1] : null;
  }, [syncedData]);

  // Current display point (Hovered candle if active, else latest)
  const displayPoint = hoveredPoint || latestPoint;
  const activePrice = livePrice ?? displayPoint?.close ?? indianTickers[symbol]?.price ?? 0;

  // 1. Fetch candle data and compute all indicators ONLY on symbol/timeframe change
  useEffect(() => {
    let isDisposed = false;
    const cleanSym = symbol.replace("-EQ", "");
    const limit = timeframe === "1D" ? 365 : timeframe === "1h" ? 250 : timeframe === "15m" ? 200 : 160;

    setIsLoadingHistory(true);
    setHistoryError(null);

    fetch(`${getApiBaseUrl()}/api/v1/fno/history/${encodeURIComponent(cleanSym)}?timeframe=${timeframe}&limit=${limit}`)
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status} loading history for ${cleanSym}`);
        }
        return res.json();
      })
      .then((data: CandlestickData[]) => {
        if (isDisposed) return;
        if (!Array.isArray(data) || data.length === 0) {
          setRawCandles([]);
          setSyncedData([]);
          timeMapRef.current = new Map();
          setTimeMap(new Map());
          setHistoryError(`No candle data available for ${cleanSym} (${timeframe}).`);
          return;
        }

        setRawCandles(data);
        const { points, timeMap: tMap } = computeAllIndicators(data);
        setSyncedData(points);
        setTimeMap(tMap);
        timeMapRef.current = tMap;
        latestCandleRef.current = { ...data[data.length - 1] };
        setLivePrice(data[data.length - 1].close);
      })
      .catch((err) => {
        if (!isDisposed) {
          setHistoryError(err?.message || "Failed to fetch candle history.");
        }
      })
      .finally(() => {
        if (!isDisposed) setIsLoadingHistory(false);
      });

    return () => {
      isDisposed = true;
    };
  }, [symbol, timeframe, historyReloadKey]);

  // 2. Initialize Chart & ResizeObserver once per chartType (no flicker or refetch on indicator toggle)
  useEffect(() => {
    if (!chartContainerRef.current) return;
    let isDisposed = false;

    if (chartRef.current) {
      try { chartRef.current.remove(); } catch {}
      chartRef.current = null;
    }

    const container = chartContainerRef.current;
    const width = container.clientWidth || 1000;
    const height = container.clientHeight || 450;
    setChartDims({ width, height });

    const chart = createChart(container, {
      width,
      height,
      layout: {
        background: { type: ColorType.Solid, color: "#111614" },
        textColor: "#A7ADA8",
        fontSize: 11,
        fontFamily: "var(--font-mono, monospace)"
      },
      localization: {
        timeFormatter: formatChartTimeIST,
      },
      grid: {
        vertLines: { color: "rgba(255, 255, 255, 0.04)" },
        horzLines: { color: "rgba(255, 255, 255, 0.04)" }
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: {
          color: "rgba(255, 255, 255, 0.35)",
          width: 1,
          style: 3,
          visible: true,
          labelBackgroundColor: "#161C19"
        },
        horzLine: {
          color: "rgba(255, 255, 255, 0.35)",
          width: 1,
          style: 3,
          visible: true,
          labelBackgroundColor: "#161C19"
        }
      },
      rightPriceScale: {
        borderColor: "rgba(255, 255, 255, 0.08)",
        scaleMargins: { top: 0.08, bottom: 0.2 }
      },
      timeScale: {
        borderColor: "rgba(255, 255, 255, 0.08)",
        timeVisible: true,
        secondsVisible: false
      }
    });

    chartRef.current = chart;

    let mainSeries: ISeriesApi<any>;
    if (chartType === "LINE") {
      mainSeries = chart.addLineSeries({ color: "#42A77A", lineWidth: 2, priceLineVisible: true });
    } else if (chartType === "AREA") {
      mainSeries = chart.addAreaSeries({
        topColor: "rgba(66, 167, 122, 0.3)",
        bottomColor: "rgba(66, 167, 122, 0.0)",
        lineColor: "#42A77A",
        lineWidth: 2
      });
    } else {
      mainSeries = chart.addCandlestickSeries({
        upColor: "#42A77A",
        downColor: "#C45D62",
        borderVisible: false,
        wickUpColor: "#42A77A",
        wickDownColor: "#C45D62"
      });
    }

    seriesRef.current = mainSeries;

    const volumeSeries = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "",
    });
    volumeSeries.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    volumeSeriesRef.current = volumeSeries;

    try {
      ema9SeriesRef.current = chart.addLineSeries({ color: "#38bdf8", lineWidth: 1, visible: false, priceLineVisible: false });
      ema20SeriesRef.current = chart.addLineSeries({ color: "#fbbf24", lineWidth: 1, visible: false, priceLineVisible: false });
      ema50SeriesRef.current = chart.addLineSeries({ color: "#a855f7", lineWidth: 1, visible: false, priceLineVisible: false });
      ema200SeriesRef.current = chart.addLineSeries({ color: "#f43f5e", lineWidth: 2, visible: false, priceLineVisible: false });
      bbUpperSeriesRef.current = chart.addLineSeries({ color: "rgba(148, 163, 184, 0.65)", lineWidth: 1, lineStyle: 2, visible: false, priceLineVisible: false });
      bbLowerSeriesRef.current = chart.addLineSeries({ color: "rgba(148, 163, 184, 0.65)", lineWidth: 1, lineStyle: 2, visible: false, priceLineVisible: false });
      vwapSeriesRef.current = chart.addLineSeries({ color: "#C8A96B", lineWidth: 2, visible: false, priceLineVisible: false });
      stSeriesRef.current = chart.addLineSeries({ color: "#159570", lineWidth: 2, visible: false, priceLineVisible: false });
    } catch {}

    chart.subscribeCrosshairMove((param: MouseEventParams) => {
      if (isDisposed || !param || !param.time) {
        setHoveredPoint(null);
        return;
      }
      const pt = timeMapRef.current.get(param.time as any) || timeMapRef.current.get(String(param.time));
      if (pt) {
        setHoveredPoint(pt);
      }
    });

    const handleResize = () => {
      if (isDisposed) return;
      if (chartContainerRef.current && chartRef.current) {
        const w = chartContainerRef.current.clientWidth;
        const h = chartContainerRef.current.clientHeight;
        if (w > 0 && h > 0) {
          chartRef.current.applyOptions({ width: w, height: h });
          setChartDims({ width: w, height: h });
        }
      }
    };
    window.addEventListener("resize", handleResize);

    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined" && chartContainerRef.current) {
      resizeObserver = new ResizeObserver(handleResize);
      resizeObserver.observe(chartContainerRef.current);
    }

    return () => {
      isDisposed = true;
      window.removeEventListener("resize", handleResize);
      if (resizeObserver) {
        try { resizeObserver.disconnect(); } catch {}
      }
      try { chart.remove(); } catch {}
      chartRef.current = null;
      seriesRef.current = null;
      volumeSeriesRef.current = null;
      ema9SeriesRef.current = null;
      ema20SeriesRef.current = null;
      ema50SeriesRef.current = null;
      ema200SeriesRef.current = null;
      bbUpperSeriesRef.current = null;
      bbLowerSeriesRef.current = null;
      vwapSeriesRef.current = null;
      stSeriesRef.current = null;
    };
  }, [chartType]);

  // 3. Populate series & toggle overlays instantaneously
  useEffect(() => {
    if (!chartRef.current || !seriesRef.current || rawCandles.length === 0) return;
    try {
      if (chartType === "LINE" || chartType === "AREA") {
        seriesRef.current.setData(rawCandles.map((c) => ({ time: c.time, value: c.close })));
      } else if (chartType === "HEIKIN_ASHI") {
        const ha = computeHeikinAshi(rawCandles);
        latestHaRef.current = ha.length > 0 ? { ...ha[ha.length - 1] } : null;
        seriesRef.current.setData(ha);
      } else {
        latestHaRef.current = null;
        seriesRef.current.setData(rawCandles);
      }

      if (volumeSeriesRef.current) {
        volumeSeriesRef.current.applyOptions({ visible: showVolume });
        if (showVolume) {
          volumeSeriesRef.current.setData(
            rawCandles.map((c) => ({
              time: c.time,
              value: c.volume || 0,
              color: c.close >= c.open ? "rgba(66, 167, 122, 0.35)" : "rgba(196, 93, 98, 0.35)",
            })) as HistogramData[]
          );
        }
      }

      const syncLine = (ref: React.MutableRefObject<ISeriesApi<"Line"> | null>, visible: boolean, extract: (pt: SyncedIndicatorPoint) => number) => {
        if (!ref.current) return;
        ref.current.applyOptions({ visible });
        if (visible && syncedData.length > 0) {
          ref.current.setData(syncedData.map((pt) => ({ time: pt.time, value: extract(pt) })));
        }
      };

      syncLine(ema9SeriesRef, indicators.ema9, (p) => p.ema9);
      syncLine(ema20SeriesRef, indicators.ema20, (p) => p.ema20);
      syncLine(ema50SeriesRef, indicators.ema50, (p) => p.ema50);
      syncLine(ema200SeriesRef, indicators.ema200, (p) => p.sma200);
      syncLine(bbUpperSeriesRef, indicators.bollingerBands, (p) => p.bbUpper);
      syncLine(bbLowerSeriesRef, indicators.bollingerBands, (p) => p.bbLower);
      syncLine(vwapSeriesRef, indicators.vwap, (p) => p.vwap);
      syncLine(stSeriesRef, indicators.supertrend, (p) => p.supertrend);

      chartRef.current.timeScale().fitContent();
    } catch {}
  }, [rawCandles, syncedData, chartType, indicators, showVolume]);

  // 4. Live WebSocket ticks for Equity Terminal
  useEffect(() => {
    let isDisposed = false;
    const ws = new WebSocket(`${getWsBaseUrl()}/ws/live-feed`);

    ws.onopen = () => {
      setFeedStatus("CONNECTING");
      ws.send(JSON.stringify({ action: "subscribe", symbols: [symbol] }));
    };
    ws.onclose = () => setFeedStatus("RECONNECTING");
    ws.onerror = () => setFeedStatus("RECONNECTING");

    ws.onmessage = (event) => {
      if (isDisposed) return;
      try {
        const msg = JSON.parse(event.data);
        if (!msg) return;
        if (msg.type === "BAR") {
          lastFeedTickRef.current = Date.now();
          setFeedStatus("LIVE");
        }
        if (msg.type === "BAR" && msg.timeframe === timeframe &&
            String(msg.symbol || "").replace("-EQ", "").trim().toUpperCase() === symbol.replace("-EQ", "").trim().toUpperCase()) {
          const bar: CandlePoint = { time: Number(msg.time) as any, open: Number(msg.open), high: Number(msg.high), low: Number(msg.low), close: Number(msg.close) };
          latestCandleRef.current = bar;
          seriesRef.current?.update(bar);
          setLivePrice(bar.close);
          return;
        }
        if (msg.type !== "TICK") return;
        lastFeedTickRef.current = Date.now();
        setFeedStatus(msg.ticker?.is_simulated ? "CONNECTING" : "LIVE");
        const targetSym = symbol.replace("-EQ", "").trim().toUpperCase();
        const msgSym = (msg.symbol || "").replace("-EQ", "").trim().toUpperCase();
        const msgClean = (msg.symbol_clean || "").replace("-EQ", "").trim().toUpperCase();
        if (targetSym !== msgSym && targetSym !== msgClean) return;

        const tickPrice: number | null = msg.ticker ? msg.ticker.price : (msg.candle ? msg.candle.close : null);
        if (tickPrice == null || !seriesRef.current || !latestCandleRef.current) return;

        const intervalSec =
          timeframe === "1m" ? 60 : timeframe === "5m" ? 300 : timeframe === "15m" ? 900 : timeframe === "1h" ? 3600 : 86400;
        const nextRaw = aggregateLiveTick(latestCandleRef.current, tickPrice, intervalSec, timeframe === "1D");
        latestCandleRef.current = nextRaw;
        setLivePrice(nextRaw.close);

        if (chartType === "LINE" || chartType === "AREA") {
          seriesRef.current.update({ time: nextRaw.time, value: nextRaw.close });
        } else if (chartType === "HEIKIN_ASHI") {
          const prevHa = latestHaRef.current || nextRaw;
          const haClose = (nextRaw.open + nextRaw.high + nextRaw.low + nextRaw.close) / 4;
          const haOpen = nextRaw.time > prevHa.time ? (prevHa.open + prevHa.close) / 2 : prevHa.open;
          const haBar: CandlePoint = {
            time: nextRaw.time,
            open: Number(haOpen.toFixed(2)),
            high: Number(Math.max(nextRaw.high, haOpen, haClose).toFixed(2)),
            low: Number(Math.min(nextRaw.low, haOpen, haClose).toFixed(2)),
            close: Number(haClose.toFixed(2)),
          };
          latestHaRef.current = haBar;
          seriesRef.current.update(haBar);
        } else {
          seriesRef.current.update(nextRaw);
        }
      } catch {}
    };

    return () => {
      isDisposed = true;
      try { ws.close(); } catch {}
    };
  }, [symbol, timeframe, chartType]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (lastFeedTickRef.current && Date.now() - lastFeedTickRef.current > 10_000) setFeedStatus("STALE");
    }, 1000);
    return () => window.clearInterval(timer);
  }, []);

  // 5. Keyboard shortcuts: / opens symbol search, Esc resets tool & menus, F fits chart
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (e.key === "Escape") {
        setActiveTool("CURSOR");
        setShowSymbolDropdown(false);
        setShowChartTypeMenu(false);
        setShowIndicatorMenu(false);
        return;
      }
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "/") {
        e.preventDefault();
        setShowSymbolDropdown(true);
      } else if (e.key === "f" || e.key === "F") {
        chartRef.current?.timeScale().fitContent();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Build searchable catalog from live indianTickers + NIFTY_EQUITIES fallback
  const allEquities = useMemo(() => {
    const map = new Map<string, { symbol: string; name: string; sector: string }>();
    for (const eq of NIFTY_EQUITIES) {
      map.set(eq.symbol, eq);
    }
    for (const t of Object.values(indianTickers)) {
      const clean = (t.symbol || "").replace("-EQ", "").trim().toUpperCase();
      if (!clean) continue;
      if (!map.has(clean)) {
        map.set(clean, {
          symbol: clean,
          name: t.company_name || clean,
          sector: t.sector || "NSE",
        });
      }
    }
    return Array.from(map.values()).sort((a, b) => a.symbol.localeCompare(b.symbol));
  }, [indianTickers]);

  // Filtered equities list
  const filteredEquities = useMemo(() => {
    if (!symbolFilter) return allEquities;
    const q = symbolFilter.toLowerCase();
    return allEquities.filter(
      (e) =>
        e.symbol.toLowerCase().includes(q) ||
        e.name.toLowerCase().includes(q) ||
        e.sector.toLowerCase().includes(q)
    );
  }, [allEquities, symbolFilter]);

  const handleZoomRange = (bars: number) => {
    if (!chartRef.current || rawCandles.length === 0) return;
    chartRef.current.timeScale().setVisibleLogicalRange({
      from: Math.max(0, rawCandles.length - bars),
      to: rawCandles.length - 1,
    });
  };

  const toggleIndicator = (key: keyof IndicatorConfig) => {
    setIndicators((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  return (
    <div className="flex flex-col w-full h-[calc(100vh-4.5rem)] bg-[#0C100F] text-[#F2F0E8] overflow-hidden font-mono select-none rounded-sm border border-white/[0.065] shadow-2xl">
      {/* Top Header & Ticker Strip */}
      <div className="flex flex-wrap items-center justify-between px-3 py-2 bg-[#111614] border-b border-white/[0.065] text-xs shrink-0 gap-2 font-sans">
        {/* Left: Brand & Symbol Selector */}
        <div className="flex items-center space-x-2.5">
          <div className="flex items-center space-x-1.5 bg-[#161C19] border border-[#159570]/30 px-2.5 py-1 rounded-sm shadow-sm">
            <span className="w-2 h-2 rounded-full bg-[#159570] animate-pulse" />
            <span className="font-bold text-[#F2F0E8] text-xs font-mono">EQUITY TERMINAL</span>
            <span className="text-[10px] bg-[#159570]/20 text-[#42A77A] font-semibold px-1.5 py-0.2 rounded font-mono">
              SYNCED HOVER
            </span>
          </div>

          {/* Symbol Dropdown */}
          <div className="relative">
            <button
              onClick={() => setShowSymbolDropdown(!showSymbolDropdown)}
              className="flex items-center space-x-2 bg-[#0C100F] border border-white/[0.08] hover:border-[#159570]/50 px-3 py-1 rounded-sm text-xs font-mono transition-colors"
            >
              <span className="font-bold text-[#F2F0E8]">{symbol}</span>
              <span className="text-[10px] text-[#A7ADA8] font-sans">NSE</span>
              <ChevronDown className="h-3 w-3 text-[#68716C]" />
            </button>

            {showSymbolDropdown && (
              <div className="absolute left-0 top-full mt-1 w-72 bg-[#161C19] border border-white/[0.1] rounded-sm p-2 shadow-2xl z-50 space-y-1 font-mono">
                <div className="flex items-center space-x-1.5 px-2 py-1 bg-[#0C100F] rounded border border-white/[0.06] mb-1.5">
                  <Search className="h-3.5 w-3.5 text-[#68716C]" />
                  <input
                    type="text"
                    placeholder="Search Nifty 50..."
                    value={symbolFilter}
                    onChange={(e) => setSymbolFilter(e.target.value)}
                    className="w-full bg-transparent text-xs text-[#F2F0E8] focus:outline-none"
                    autoFocus
                  />
                </div>
                <div className="max-h-56 overflow-y-auto space-y-0.5">
                  {filteredEquities.map((item) => (
                    <button
                      key={item.symbol}
                      onClick={() => {
                        setSymbol(item.symbol);
                        setSelectedFnoSymbol(item.symbol);
                        setShowSymbolDropdown(false);
                      }}
                      className={`w-full text-left px-2.5 py-1.5 rounded-sm text-xs flex items-center justify-between transition-colors ${
                        symbol === item.symbol
                          ? "bg-[#159570]/15 text-[#42A77A] font-semibold"
                          : "text-[#A7ADA8] hover:bg-[#1B2420] hover:text-[#F2F0E8]"
                      }`}
                    >
                      <div>
                        <div className="font-bold text-[#F2F0E8]">{item.symbol}</div>
                        <div className="text-[10px] text-[#68716C] font-sans">{item.name}</div>
                      </div>
                      <span className="text-[10px] text-[#A7ADA8] font-sans">{item.sector}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Timeframe Pills */}
          <div className="flex items-center bg-[#0C100F] border border-white/[0.065] rounded-sm p-0.5 font-mono">
            {(["1m", "5m", "15m", "1h", "1D"] as const).map((tf) => (
              <button
                key={tf}
                onClick={() => setTimeframe(tf)}
                className={`px-2 py-0.5 rounded-sm text-[11px] font-medium transition-all ${
                  timeframe === tf
                    ? "bg-[#161C19] text-[#F2F0E8] border border-white/[0.08] shadow-sm font-semibold"
                    : "text-[#68716C] hover:text-[#A7ADA8]"
                }`}
              >
                {tf}
              </button>
            ))}
          </div>

          {/* Chart Style Switcher */}
          <div className="relative font-mono">
            <button
              onClick={() => setShowChartTypeMenu(!showChartTypeMenu)}
              className="flex items-center space-x-1.5 bg-[#0C100F] border border-white/[0.065] hover:border-white/[0.12] px-2 py-1 rounded-sm text-[#F2F0E8]"
            >
              {chartType === "CANDLE" && <CandlestickChart className="h-3.5 w-3.5 text-[#159570]" />}
              {chartType === "LINE" && <LineChart className="h-3.5 w-3.5 text-[#159570]" />}
              {chartType === "AREA" && <BarChart3 className="h-3.5 w-3.5 text-[#159570]" />}
              <span className="text-[11px] capitalize">{chartType.toLowerCase()}</span>
              <ChevronDown className="h-3 w-3 text-[#68716C]" />
            </button>

            {showChartTypeMenu && (
              <div className="absolute left-0 top-full mt-1 w-36 bg-[#161C19] border border-white/[0.08] rounded-sm p-1 shadow-2xl z-40 space-y-0.5">
                {[
                  { id: "CANDLE", label: "Candlestick" },
                  { id: "HEIKIN_ASHI", label: "Heikin Ashi" },
                  { id: "LINE", label: "Line Chart" },
                  { id: "AREA", label: "Area/Mountain" }
                ].map((c) => (
                  <button
                    key={c.id}
                    onClick={() => {
                      setChartType(c.id as ChartType);
                      setShowChartTypeMenu(false);
                    }}
                    className={`w-full text-left px-2 py-1 rounded-sm text-xs flex items-center justify-between ${
                      chartType === c.id ? "bg-[#159570]/15 text-[#42A77A] font-semibold" : "text-[#A7ADA8] hover:bg-[#1B2420]"
                    }`}
                  >
                    <span>{c.label}</span>
                    {chartType === c.id && <Check className="h-3 w-3 text-[#42A77A]" />}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Indicators Multi-Toggle Dropdown */}
          <div className="relative font-mono">
            <button
              onClick={() => setShowIndicatorMenu(!showIndicatorMenu)}
              className="flex items-center space-x-1.5 bg-[#0C100F] border border-white/[0.065] hover:border-white/[0.12] px-2.5 py-1 rounded-sm text-[#F2F0E8]"
            >
              <Sliders className="h-3.5 w-3.5 text-[#159570]" />
              <span className="text-[11px] font-medium">Indicators</span>
              <ChevronDown className="h-3 w-3 text-[#68716C]" />
            </button>

            {showIndicatorMenu && (
              <div className="absolute left-0 top-full mt-1 w-64 bg-[#161C19] border border-white/[0.08] rounded-sm p-2 shadow-2xl z-40 space-y-1">
                <div className="px-2 py-1 text-[10px] font-mono text-[#A7ADA8] uppercase font-semibold border-b border-white/[0.065]">
                  Active Indicators &amp; Oscillators
                </div>
                {[
                  { key: "rsi" as const, label: "RSI (14) Sub-Panel", color: "#C8A96B" },
                  { key: "macd" as const, label: "MACD (12, 26, 9) Sub-Panel", color: "#42A77A" },
                  { key: "ema9" as const, label: "EMA 9 (Fast Trend)", color: "#38bdf8" },
                  { key: "ema20" as const, label: "EMA 20 (Momentum)", color: "#fbbf24" },
                  { key: "ema50" as const, label: "EMA 50 (Major)", color: "#a855f7" },
                  { key: "ema200" as const, label: "SMA 200 (Long Term)", color: "#f43f5e" },
                  { key: "bollingerBands" as const, label: "Bollinger Bands (20, 2σ)", color: "#94a3b8" },
                  { key: "vwap" as const, label: "Session VWAP", color: "#C8A96B" },
                  { key: "supertrend" as const, label: "SuperTrend (10, 3)", color: "#159570" }
                ].map((ind) => (
                  <button
                    key={ind.key}
                    onClick={() => toggleIndicator(ind.key)}
                    className="w-full flex items-center justify-between px-2 py-1.5 rounded-sm hover:bg-[#1B2420] text-[#A7ADA8] text-xs transition-colors"
                  >
                    <div className="flex items-center space-x-2">
                      <span className="w-2 h-2 rounded-full" style={{ backgroundColor: ind.color }} />
                      <span className={indicators[ind.key] ? "font-semibold text-[#F2F0E8]" : "text-[#A7ADA8]"}>
                        {ind.label}
                      </span>
                    </div>
                    {indicators[ind.key] && <Check className="h-3.5 w-3.5 text-[#42A77A]" />}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* Right: Quick Trade Action Buttons */}
        <div className="flex items-center space-x-2">
          <button
            onClick={() => setShowDataTable(!showDataTable)}
            className={`flex items-center space-x-1.5 px-2.5 py-1 rounded-sm text-xs transition-all border ${
              showDataTable
                ? "bg-[#159570]/20 text-[#42A77A] border-[#159570]/40 font-semibold"
                : "bg-[#0C100F] text-[#A7ADA8] border-white/[0.065] hover:text-[#F2F0E8]"
            }`}
          >
            <Table className="h-3.5 w-3.5" />
            <span>Data Grid</span>
          </button>

          <button
            onClick={() => {
              setOrderSide("BUY");
              setIsOrderModalOpen(true);
            }}
            className="flex items-center space-x-1 bg-[#159570] hover:bg-[#0E6B50] text-[#F2F0E8] font-medium px-3 py-1 rounded-sm text-xs transition-all shadow-sm"
          >
            <TrendingUp className="h-3.5 w-3.5" />
            <span>BUY</span>
          </button>
          <button
            onClick={() => {
              setOrderSide("SELL");
              setIsOrderModalOpen(true);
            }}
            className="flex items-center space-x-1 bg-[#C45D62] hover:bg-[#A84B50] text-[#F2F0E8] font-medium px-3 py-1 rounded-sm text-xs transition-all shadow-sm"
          >
            <TrendingDown className="h-3.5 w-3.5" />
            <span>SELL</span>
          </button>
        </div>
      </div>

      {/* Synchronized Live Hover HUD Bar */}
      <div className="flex flex-wrap items-center justify-between px-3 py-1.5 bg-[#0C100F] border-b border-white/[0.065] text-xs font-mono shrink-0 gap-3">
        {displayPoint ? (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] tabular-nums">
            {/* Timestamp */}
            <div className="flex items-center space-x-1 text-[#68716C]">
              <Clock className="h-3 w-3 text-[#159570]" />
              <span className="text-[#A7ADA8] font-semibold">{displayPoint.dateStr}</span>
              {hoveredPoint && (
                <span className="bg-[#159570]/20 text-[#42A77A] px-1 rounded text-[9px] font-bold">
                  MATCHED
                </span>
              )}
            </div>

            {/* OHLC */}
            <div className="flex items-center space-x-2.5">
              <span>O: <strong className="text-[#F2F0E8]">₹{displayPoint.open.toFixed(2)}</strong></span>
              <span>H: <strong className="text-[#F2F0E8]">₹{displayPoint.high.toFixed(2)}</strong></span>
              <span>L: <strong className="text-[#F2F0E8]">₹{displayPoint.low.toFixed(2)}</strong></span>
              <span>C: <strong className={displayPoint.isGreen ? "text-[#42A77A]" : "text-[#C45D62]"}>₹{displayPoint.close.toFixed(2)}</strong></span>
              <span className={displayPoint.isGreen ? "text-[#42A77A]" : "text-[#C45D62]"}>
                ({displayPoint.isGreen ? "+" : ""}{displayPoint.changePct.toFixed(2)}%)
              </span>
            </div>

            {/* Exact RSI Match */}
            <div className="flex items-center space-x-1 border-l border-white/[0.08] pl-3">
              <span className="text-[#A7ADA8]">RSI(14):</span>
              <strong className={`font-bold ${
                displayPoint.rsi >= 70 ? "text-[#C45D62]" : displayPoint.rsi <= 30 ? "text-[#42A77A]" : "text-[#F2F0E8]"
              }`}>
                {displayPoint.rsi.toFixed(2)}
              </strong>
              <span className="text-[9px] px-1 rounded bg-[#161C19] text-[#A7ADA8] border border-white/[0.06]">
                {displayPoint.rsiStatus}
              </span>
            </div>

            {/* Exact MACD Match */}
            <div className="flex items-center space-x-2 border-l border-white/[0.08] pl-3">
              <span>MACD: <strong className={displayPoint.macd >= 0 ? "text-[#42A77A]" : "text-[#C45D62]"}>{displayPoint.macd >= 0 ? `+${displayPoint.macd.toFixed(2)}` : displayPoint.macd.toFixed(2)}</strong></span>
              <span>Sig: <strong className="text-[#C8A96B]">{displayPoint.macdSignal >= 0 ? `+${displayPoint.macdSignal.toFixed(2)}` : displayPoint.macdSignal.toFixed(2)}</strong></span>
              <span>Hist: <strong className={displayPoint.macdHist >= 0 ? "text-[#42A77A]" : "text-[#C45D62]"}>{displayPoint.macdHist >= 0 ? `+${displayPoint.macdHist.toFixed(2)}` : displayPoint.macdHist.toFixed(2)}</strong></span>
            </div>

            {/* Moving Averages */}
            <div className="hidden lg:flex items-center space-x-2 border-l border-white/[0.08] pl-3 text-[10px] text-[#A7ADA8]">
              <span>EMA9: <span className="text-[#38bdf8]">₹{displayPoint.ema9}</span></span>
              <span>EMA20: <span className="text-[#fbbf24]">₹{displayPoint.ema20}</span></span>
              <span>SMA200: <span className="text-[#f43f5e]">₹{displayPoint.sma200}</span></span>
            </div>
          </div>
        ) : (
          <div className="text-[11px] text-[#68716C] italic font-sans flex items-center space-x-2">
            <Activity className="h-3.5 w-3.5 text-[#159570] animate-pulse" />
            <span>Hover on candlestick chart to view exact matched indicators</span>
          </div>
        )}

        <div className="text-[10px] text-[#68716C] flex items-center space-x-1.5 font-sans">
          <ShieldCheck className="h-3.5 w-3.5 text-[#159570]" />
          <span>REAL-TIME DUAL SYNC</span>
        </div>
      </div>

      {/* Quick-Access Overlay, Zoom & Reset Strip */}
      <div className="flex flex-wrap items-center justify-between px-3 py-1 bg-[#111614] border-b border-white/[0.065] text-[10px] font-mono shrink-0 gap-2">
        <div className="flex flex-wrap items-center gap-1">
          <span className="text-[#68716C] mr-1">QUICK OVERLAYS:</span>
          {(
            [
              { key: "ema9" as const, label: "EMA9", color: "#38bdf8" },
              { key: "ema20" as const, label: "EMA20", color: "#fbbf24" },
              { key: "ema200" as const, label: "SMA200", color: "#f43f5e" },
              { key: "bollingerBands" as const, label: "BB(20)", color: "#94a3b8" },
              { key: "vwap" as const, label: "VWAP", color: "#C8A96B" },
              { key: "supertrend" as const, label: "SuperTrend", color: "#159570" },
              { key: "rsi" as const, label: "RSI", color: "#C8A96B" },
              { key: "macd" as const, label: "MACD", color: "#42A77A" },
            ]
          ).map((item) => (
            <button
              key={item.key}
              onClick={() => toggleIndicator(item.key)}
              className={`px-2 py-0.5 rounded-sm border transition-colors flex items-center gap-1 ${
                indicators[item.key]
                  ? "bg-[#161C19] text-[#F2F0E8] border-[#159570]/50"
                  : "bg-[#0C100F] text-[#68716C] border-white/[0.05] hover:text-[#A7ADA8]"
              }`}
            >
              <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: item.color }} />
              <span>{item.label}</span>
            </button>
          ))}
          <button
            onClick={() => setShowVolume((v) => !v)}
            className={`px-2 py-0.5 rounded-sm border transition-colors ${
              showVolume
                ? "bg-[#161C19] text-[#F2F0E8] border-[#159570]/50"
                : "bg-[#0C100F] text-[#68716C] border-white/[0.05] hover:text-[#A7ADA8]"
            }`}
          >
            VOL
          </button>
        </div>

        <div className="flex items-center gap-1">
          {timeframe === "1D" && (
            <>
              {[
                { label: "1M", bars: 22 },
                { label: "3M", bars: 66 },
                { label: "6M", bars: 130 },
                { label: "1Y", bars: 253 },
              ].map((z) => (
                <button
                  key={z.label}
                  onClick={() => handleZoomRange(z.bars)}
                  className="px-1.5 py-0.5 rounded-sm bg-[#0C100F] border border-white/[0.06] text-[#A7ADA8] hover:text-[#F2F0E8] hover:border-white/[0.15]"
                >
                  {z.label}
                </button>
              ))}
            </>
          )}
          <button
            onClick={() => chartRef.current?.timeScale().fitContent()}
            title="Reset zoom & fit all candles (Shortcut: F)"
            className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-[#0C100F] border border-white/[0.08] text-[#42A77A] hover:bg-[#159570]/15"
          >
            <Maximize2 className="h-3 w-3" />
            <span>Fit (F)</span>
          </button>
        </div>
      </div>

      {/* Main Workspace Area */}
      <div className="flex-1 flex overflow-hidden">
        {/* Left Floating Drawing & Tool Bar */}
        <div className="relative">
          <ChartToolbar
            activeTool={activeTool}
            setActiveTool={setActiveTool}
            strokeColor={strokeColor}
            setStrokeColor={setStrokeColor}
            strokeWidth={strokeWidth}
            setStrokeWidth={setStrokeWidth}
            onUndo={() => setDrawings((prev) => prev.slice(0, -1))}
            onClear={() => setDrawings([])}
            onOpenGoalMatcher={() => setIsGoalMatcherOpen(true)}
            onOpenOverview={() => setIsOverviewOpen(true)}
            onOpenOrderModal={() => setIsOrderModalOpen(true)}
          />
        </div>

        {/* Center: Candlestick Chart & Synchronized Indicator Sub-Panels */}
        <div className="flex-1 flex flex-col overflow-hidden relative">
          {/* Candlestick Canvas Container */}
          <div className="flex-1 w-full relative">
            <div ref={chartContainerRef} className="absolute inset-0 w-full h-full" />
            <div className={`absolute right-3 top-3 z-20 rounded-sm border px-2 py-1 text-[10px] font-mono font-semibold ${feedStatus === "LIVE" ? "border-[#42A77A]/40 bg-[#111614]/90 text-[#42A77A]" : feedStatus === "STALE" || feedStatus === "RECONNECTING" ? "border-[#C45D62]/40 bg-[#111614]/90 text-[#C45D62]" : "border-[#D3A84C]/40 bg-[#111614]/90 text-[#D3A84C]"}`}>
              {feedStatus === "LIVE" ? "LIVE" : feedStatus === "STALE" ? "STALE >10s" : feedStatus === "RECONNECTING" ? "RECONNECTING" : "CONNECTING"}
            </div>

            {isLoadingHistory && (
              <div className="absolute inset-0 z-30 flex items-center justify-center bg-[#0C100F]/65 backdrop-blur-[1px] pointer-events-none">
                <div className="flex items-center gap-2 px-3 py-1.5 rounded bg-[#161C19] border border-white/[0.08] text-xs text-[#A7ADA8]">
                  <RefreshCw className="h-3.5 w-3.5 text-[#159570] animate-spin" />
                  <span>Loading {symbol} ({timeframe})...</span>
                </div>
              </div>
            )}

            {historyError && !isLoadingHistory && (
              <div className="absolute inset-0 z-30 flex items-center justify-center bg-[#0C100F]/85">
                <div className="flex flex-col items-center gap-2 px-4 py-3 rounded bg-[#161C19] border border-[#C45D62]/40 text-xs text-[#F2F0E8]">
                  <span className="text-[#C45D62] font-semibold">{historyError}</span>
                  <button
                    onClick={() => setHistoryReloadKey((k) => k + 1)}
                    className="flex items-center gap-1.5 px-3 py-1 rounded bg-[#159570] hover:bg-[#0E6B50] text-xs font-sans font-semibold"
                  >
                    <RefreshCw className="h-3 w-3" />
                    <span>Retry Feed</span>
                  </button>
                </div>
              </div>
            )}

            <ChartDrawingOverlay
              activeTool={activeTool}
              setActiveTool={setActiveTool}
              strokeColor={strokeColor}
              strokeWidth={strokeWidth}
              drawings={drawings}
              setDrawings={setDrawings}
              currentSpotPrice={activePrice}
              prediction={null}
              width={chartDims.width}
              height={chartDims.height}
              onTradePattern={(side) => {
                setOrderSide(side);
                setIsOrderModalOpen(true);
              }}
            />
          </div>

          {/* Synchronized RSI and MACD Indicator Sub-Panel */}
          <IndicatorsSubPanel
            indicators={indicators}
            onCloseIndicator={(k) => setIndicators((prev) => ({ ...prev, [k]: false }))}
            width={chartDims.width}
            data={syncedData}
            hoveredPoint={hoveredPoint}
            onHoverIndex={(idx) => {
              if (idx !== null && idx >= 0 && idx < syncedData.length) {
                setHoveredPoint(syncedData[idx]);
              } else {
                setHoveredPoint(null);
              }
            }}
          />
        </div>
      </div>

      {/* Bottom Collapsible Exact Matching Data Table */}
      {showDataTable && (
        <div className="h-44 border-t border-white/[0.08] bg-[#0C100F] flex flex-col font-mono text-[11px] shrink-0">
          <div className="px-3 py-1.5 bg-[#111614] border-b border-white/[0.06] flex items-center justify-between text-[#A7ADA8] text-[10px]">
            <span className="font-bold text-[#F2F0E8]">SYNCHRONIZED CANDLESTICK &amp; QUANT DATA ENGINE</span>
            <span>Showing last {Math.min(30, syncedData.length)} candles with exact mathematical match</span>
          </div>
          <div className="flex-1 overflow-auto">
            <table className="w-full text-left border-collapse tabular-nums">
              <thead className="bg-[#111614] text-[#68716C] sticky top-0 text-[10px] border-b border-white/[0.06]">
                <tr>
                  <th className="py-1 px-2.5">Date</th>
                  <th className="py-1 px-2.5">Open</th>
                  <th className="py-1 px-2.5">High</th>
                  <th className="py-1 px-2.5">Low</th>
                  <th className="py-1 px-2.5">Close</th>
                  <th className="py-1 px-2.5">% Chg</th>
                  <th className="py-1 px-2.5 text-[#C8A96B]">RSI(14)</th>
                  <th className="py-1 px-2.5 text-[#42A77A]">MACD</th>
                  <th className="py-1 px-2.5 text-[#C8A96B]">Signal</th>
                  <th className="py-1 px-2.5">Hist</th>
                  <th className="py-1 px-2.5 text-[#38bdf8]">EMA 9</th>
                  <th className="py-1 px-2.5 text-[#fbbf24]">EMA 20</th>
                </tr>
              </thead>
              <tbody>
                {syncedData.slice(-30).reverse().map((pt) => {
                  const isHovered = hoveredPoint?.index === pt.index;
                  return (
                    <tr
                      key={pt.index}
                      onMouseEnter={() => setHoveredPoint(pt)}
                      onMouseLeave={() => setHoveredPoint(null)}
                      className={`border-b border-white/[0.03] transition-colors cursor-pointer ${
                        isHovered
                          ? "bg-[#159570]/20 text-[#F2F0E8]"
                          : "hover:bg-[#161C19] text-[#A7ADA8]"
                      }`}
                    >
                      <td className="py-1 px-2.5 text-[#F2F0E8]">{pt.dateStr}</td>
                      <td className="py-1 px-2.5">₹{pt.open.toFixed(2)}</td>
                      <td className="py-1 px-2.5">₹{pt.high.toFixed(2)}</td>
                      <td className="py-1 px-2.5">₹{pt.low.toFixed(2)}</td>
                      <td className={`py-1 px-2.5 font-semibold ${pt.isGreen ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                        ₹{pt.close.toFixed(2)}
                      </td>
                      <td className={`py-1 px-2.5 ${pt.isGreen ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                        {pt.isGreen ? "+" : ""}{pt.changePct.toFixed(2)}%
                      </td>
                      <td className="py-1 px-2.5 font-bold text-[#C8A96B]">{pt.rsi.toFixed(2)}</td>
                      <td className={`py-1 px-2.5 ${pt.macd >= 0 ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                        {pt.macd >= 0 ? `+${pt.macd.toFixed(2)}` : pt.macd.toFixed(2)}
                      </td>
                      <td className="py-1 px-2.5 text-[#C8A96B]">{pt.macdSignal.toFixed(2)}</td>
                      <td className={`py-1 px-2.5 font-bold ${pt.macdHist >= 0 ? "text-[#42A77A]" : "text-[#C45D62]"}`}>
                        {pt.macdHist >= 0 ? `+${pt.macdHist.toFixed(2)}` : pt.macdHist.toFixed(2)}
                      </td>
                      <td className="py-1 px-2.5 text-[#38bdf8]">₹{pt.ema9}</td>
                      <td className="py-1 px-2.5 text-[#fbbf24]">₹{pt.ema20}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Modals & Drawers */}
      <GrowwOverviewDrawer
        symbol={symbol}
        currentPrice={activePrice}
        isOpen={isOverviewOpen}
        onClose={() => setIsOverviewOpen(false)}
        onOpenOrderModal={(side) => {
          setOrderSide(side);
          setIsOrderModalOpen(true);
        }}
      />

      <GoalMatcherDrawer
        symbol={symbol}
        currentPrice={activePrice}
        prediction={null}
        onApplyPrediction={() => {}}
        isOpen={isGoalMatcherOpen}
        onClose={() => setIsGoalMatcherOpen(false)}
      />

      <OrderExecutionModal
        symbol={symbol}
        currentPrice={activePrice}
        initialSide={orderSide}
        isOpen={isOrderModalOpen}
        onClose={() => setIsOrderModalOpen(false)}
      />
    </div>
  );
};
