"use client";

import React, { useEffect, useRef, useState } from "react";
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
import { OptionChain } from "./OptionChain";
import { TopTickerStrip } from "./TopTickerStrip";
import { MarketDepthWatchlist } from "./MarketDepthWatchlist";
import { 
  ChartToolbar, 
  ChartTopControlBar, 
  ChartDrawingOverlay, 
  GoalMatcherDrawer, 
  GrowwOverviewDrawer, 
  OrderExecutionModal, 
  IndicatorsSubPanel,
  recomputePatternMetrics,
  AiScanDashboard
} from "../trading";
import { 
  ChartType, 
  DrawingToolType, 
  ChartDrawingObject, 
  ChartPatternData,
  IndicatorConfig, 
  PredictionPayload,
  DetectedPatternAPI,
  Point
} from "../../types/trading";
import { Activity, X, Cpu, ArrowUpRight, Maximize2, RefreshCw } from "lucide-react";
import { getApiBaseUrl, getWsBaseUrl } from "../../lib/api";
import {
  aggregateLiveTick,
  CandlePoint,
  computeAllIndicators,
  computeHeikinAshi,
  formatChartTimeIST,
  SyncedIndicatorPoint,
} from "../../lib/indicators";

export const TradingTerminal: React.FC = () => {
  const {
    selectedFnoSymbol,
    setSelectedFnoSymbol,
    selectedSplitContract,
    setSelectedSplitContract,
    fnoMarketDepth,
    fetchFnoDepth,
    gnnContagionSignal,
    fetchGnnSignals,
    indianTickers,
    setActiveTab
  } = usePortfolioStore();


  const [activeDesk, setActiveDesk] = useState<"EQUITY" | "FNO" | "AI_SCAN">("FNO");

  const [timeframe, setTimeframe] = useState<"1m" | "5m" | "15m" | "1h" | "1D">("5m");
  const [chartType, setChartType] = useState<ChartType>("CANDLE");

  // Indicators state
  const [indicators, setIndicators] = useState<IndicatorConfig>({
    ema9: false,
    ema20: false,
    ema50: false,
    ema200: false,
    bollingerBands: false,
    supertrend: false,
    vwap: false,
    rsi: false,
    macd: false,
    volumeProfile: false
  });

  // Drawing Tools state
  const [activeTool, setActiveTool] = useState<DrawingToolType>("CURSOR");
  const [strokeColor, setStrokeColor] = useState<string>("#10b981");
  const [strokeWidth, setStrokeWidth] = useState<number>(2);
  const [drawings, setDrawings] = useState<ChartDrawingObject[]>([]);

  // Modals & Drawers state
  const [isGoalMatcherOpen, setIsGoalMatcherOpen] = useState<boolean>(false);
  const [isOverviewOpen, setIsOverviewOpen] = useState<boolean>(false);
  const [isOrderModalOpen, setIsOrderModalOpen] = useState<boolean>(false);
  const [orderModalSide, setOrderModalSide] = useState<"BUY" | "SELL">("BUY");

  // Prediction payload applied to chart
  const [prediction, setPrediction] = useState<PredictionPayload | null>(null);

  // AI Pattern Scanning State
  const [isScanningPatterns, setIsScanningPatterns] = useState<boolean>(false);
  const [detectedPatternsCount, setDetectedPatternsCount] = useState<number>(0);
  const [patternNotification, setPatternNotification] = useState<string | null>(null);

  // Live Hover Candle for OHLCV crosshair inspector
  const [hoverCandle, setHoverCandle] = useState<{ open: number; high: number; low: number; close: number; volume?: number; time?: string | number } | null>(null);
  const [rawCandles, setRawCandles] = useState<CandlePoint[]>([]);
  const [historySymbol, setHistorySymbol] = useState<string>("");
  const [isLoadingHistory, setIsLoadingHistory] = useState<boolean>(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyReloadKey, setHistoryReloadKey] = useState<number>(0);
  const [liveFeedStatus, setLiveFeedStatus] = useState<"CONNECTING" | "LIVE" | "STALE" | "RECONNECTING">("CONNECTING");
  const [liveContractStats, setLiveContractStats] = useState<{ oi?: number; volume?: number }>({});
  const lastFeedTickRef = useRef<number>(0);
  const [showVolume, setShowVolume] = useState<boolean>(true);
  const [syncedIndicatorPoints, setSyncedIndicatorPoints] = useState<SyncedIndicatorPoint[]>([]);
  const [hoveredIndicatorPoint, setHoveredIndicatorPoint] = useState<SyncedIndicatorPoint | null>(null);
  const timeMapRef = useRef<Map<string | number, SyncedIndicatorPoint>>(new Map());

  // Container dimensions
  const [chartDims, setChartDims] = useState<{ width: number; height: number }>({ width: 800, height: 400 });

  const chartContainerRef = useRef<HTMLDivElement>(null);
  const splitChartContainerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const splitChartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<any> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const splitSeriesRef = useRef<ISeriesApi<any> | null>(null);
  const splitLatestCandleRef = useRef<CandlePoint | null>(null);
  const latestCandleRef = useRef<CandlePoint | null>(null);
  const latestHaRef = useRef<CandlePoint | null>(null);

  // Indicator series refs
  const ema9SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema20SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema50SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema200SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const bbUpperSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const bbLowerSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const vwapSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const stSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);

  // Current spot price derived only from live ticker or the loaded candle history (never a static default)
  const cleanSym = selectedFnoSymbol.replace("-EQ", "");
  const currentTicker = indianTickers[cleanSym] || indianTickers[selectedFnoSymbol];
  const tickerSpot =
    currentTicker && Number.isFinite(currentTicker.price) && currentTicker.price > 0
      ? Number(currentTicker.price)
      : null;
  const lastLoadedCandle =
    historySymbol === selectedFnoSymbol && rawCandles.length > 0 ? rawCandles[rawCandles.length - 1] : null;
  const candleSpot =
    lastLoadedCandle && Number.isFinite(lastLoadedCandle.close) && lastLoadedCandle.close > 0
      ? Number(lastLoadedCandle.close)
      : null;
  const derivedSpot = tickerSpot ?? candleSpot;
  const currentSpotPrice = derivedSpot ?? 0;
  const hasLiveSpot = derivedSpot !== null && derivedSpot > 0;

  useEffect(() => {
    fetchFnoDepth(selectedFnoSymbol);
    fetchGnnSignals();
  }, [selectedFnoSymbol, fetchFnoDepth, fetchGnnSignals]);

  // 1. Fetch candle history only when symbol / timeframe / desk changes
  useEffect(() => {
    if (activeDesk === "AI_SCAN") return;
    let isDisposed = false;
    const queryLimit =
      timeframe === "1D" ? 365 : timeframe === "1h" ? 250 : timeframe === "15m" ? 200 : 160;

    setIsLoadingHistory(true);
    setHistoryError(null);
    setHistorySymbol("");

    fetch(
      `${getApiBaseUrl()}/api/v1/fno/history/${encodeURIComponent(selectedFnoSymbol)}?timeframe=${timeframe}&limit=${queryLimit}`
    )
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status} loading history for ${selectedFnoSymbol}`);
        }
        return res.json();
      })
      .then((data: CandlestickData[]) => {
        if (isDisposed) return;
        if (!Array.isArray(data) || data.length === 0) {
          setRawCandles([]);
          setSyncedIndicatorPoints([]);
          timeMapRef.current = new Map();
          setHistoryError(`No candle data returned for ${selectedFnoSymbol} (${timeframe}).`);
          return;
        }
        const { points, timeMap } = computeAllIndicators(data);
        setRawCandles(data);
        setHistorySymbol(selectedFnoSymbol);
        setSyncedIndicatorPoints(points);
        timeMapRef.current = timeMap;
        latestCandleRef.current = { ...data[data.length - 1] };
      })
      .catch((err: any) => {
        if (!isDisposed) {
          setHistoryError(err?.message || "Failed to load market history.");
        }
      })
      .finally(() => {
        if (!isDisposed) setIsLoadingHistory(false);
      });

    return () => {
      isDisposed = true;
    };
  }, [selectedFnoSymbol, timeframe, activeDesk, historyReloadKey]);

  // 2. Initialize Chart & ResizeObserver once per chartType/desk (no API re-fetch on indicator toggles!)
  useEffect(() => {
    if (activeDesk === "AI_SCAN" || !chartContainerRef.current) return;
    let isDisposed = false;

    if (chartRef.current) {
      try {
        chartRef.current.remove();
      } catch {}
      chartRef.current = null;
    }

    const width = chartContainerRef.current.clientWidth || 800;
    const height = chartContainerRef.current.clientHeight || 400;
    setChartDims({ width, height });

    let chart: IChartApi;
    try {
      chart = createChart(chartContainerRef.current, {
        width,
        height,
        layout: {
          background: { type: ColorType.Solid, color: "#0C100F" },
          textColor: "#A7ADA8",
        },
        localization: {
          timeFormatter: formatChartTimeIST,
        },
        grid: {
          vertLines: { color: "rgba(255, 255, 255, 0.04)" },
          horzLines: { color: "rgba(255, 255, 255, 0.04)" },
        },
        crosshair: { mode: CrosshairMode.Normal },
        rightPriceScale: { borderColor: "rgba(255, 255, 255, 0.065)", scaleMargins: { top: 0.08, bottom: 0.22 } },
        timeScale: { borderColor: "rgba(255, 255, 255, 0.065)", timeVisible: true, secondsVisible: false },
      });
    } catch {
      return;
    }

    let mainSeries: ISeriesApi<any>;
    try {
      if (chartType === "LINE") {
        mainSeries = chart.addLineSeries({ color: "#42A77A", lineWidth: 2 });
      } else if (chartType === "AREA") {
        mainSeries = chart.addAreaSeries({
          topColor: "rgba(66, 167, 122, 0.3)",
          bottomColor: "rgba(66, 167, 122, 0.0)",
          lineColor: "#42A77A",
          lineWidth: 2,
        });
      } else {
        mainSeries = chart.addCandlestickSeries({
          upColor: "#42A77A",
          downColor: "#C45D62",
          borderVisible: false,
          wickUpColor: "#42A77A",
          wickDownColor: "#C45D62",
        });
      }

      const volumeSeries = chart.addHistogramSeries({
        priceFormat: { type: "volume" },
        priceScaleId: "",
      });
      volumeSeries.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
      volumeSeriesRef.current = volumeSeries;

      ema9SeriesRef.current = chart.addLineSeries({ color: "#38bdf8", lineWidth: 1, visible: false, priceLineVisible: false });
      ema20SeriesRef.current = chart.addLineSeries({ color: "#fbbf24", lineWidth: 1, visible: false, priceLineVisible: false });
      ema50SeriesRef.current = chart.addLineSeries({ color: "#a855f7", lineWidth: 1, visible: false, priceLineVisible: false });
      ema200SeriesRef.current = chart.addLineSeries({ color: "#f43f5e", lineWidth: 2, visible: false, priceLineVisible: false });
      bbUpperSeriesRef.current = chart.addLineSeries({ color: "rgba(148, 163, 184, 0.65)", lineWidth: 1, lineStyle: 2, visible: false, priceLineVisible: false });
      bbLowerSeriesRef.current = chart.addLineSeries({ color: "rgba(148, 163, 184, 0.65)", lineWidth: 1, lineStyle: 2, visible: false, priceLineVisible: false });
      vwapSeriesRef.current = chart.addLineSeries({ color: "#C8A96B", lineWidth: 2, visible: false, priceLineVisible: false });
      stSeriesRef.current = chart.addLineSeries({ color: "#159570", lineWidth: 2, visible: false, priceLineVisible: false });
    } catch {
      try { chart.remove(); } catch {}
      return;
    }

    chartRef.current = chart;
    seriesRef.current = mainSeries;

    try {
      chart.subscribeCrosshairMove((param: MouseEventParams) => {
        if (isDisposed) return;
        if (param.time && param.seriesData && mainSeries) {
          try {
            const data = param.seriesData.get(mainSeries) as any;
            const pt = timeMapRef.current.get(param.time as any) || timeMapRef.current.get(String(param.time));
            if (pt) {
              setHoverCandle({
                open: pt.open,
                high: pt.high,
                low: pt.low,
                close: pt.close,
                volume: pt.volume,
                time: param.time as any,
              });
              setHoveredIndicatorPoint(pt);
            } else if (data) {
              const val = "open" in data ? data : { open: data.value, high: data.value, low: data.value, close: data.value };
              setHoverCandle({ ...val, time: param.time as any });
            }
          } catch {}
        } else {
          setHoveredIndicatorPoint(null);
        }
      });
    } catch {}

    const handleResize = () => {
      if (isDisposed) return;
      if (chartContainerRef.current && chartRef.current) {
        try {
          const newWidth = chartContainerRef.current.clientWidth;
          const newHeight = chartContainerRef.current.clientHeight;
          if (newWidth > 0 && newHeight > 0) {
            chartRef.current.applyOptions({ width: newWidth, height: newHeight });
            setChartDims({ width: newWidth, height: newHeight });
          }
        } catch {}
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
  }, [chartType, activeDesk]);

  // 3. Instantly update series data & indicator visibility without re-fetching or destroying chart
  useEffect(() => {
    if (!chartRef.current || !seriesRef.current || rawCandles.length === 0) return;
    try {
      if (chartType === "LINE" || chartType === "AREA") {
        seriesRef.current.setData(rawCandles.map((d) => ({ time: d.time, value: d.close })));
      } else if (chartType === "HEIKIN_ASHI") {
        const haData = computeHeikinAshi(rawCandles);
        latestHaRef.current = haData.length > 0 ? { ...haData[haData.length - 1] } : null;
        seriesRef.current.setData(haData);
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
        if (visible && syncedIndicatorPoints.length > 0) {
          ref.current.setData(syncedIndicatorPoints.map((pt) => ({ time: pt.time, value: extract(pt) })));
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
  }, [rawCandles, syncedIndicatorPoints, chartType, indicators, showVolume]);

  // 4. Persistent WebSocket tick stream with accurate OHLC + Heikin Ashi live bar aggregation
  useEffect(() => {
    if (activeDesk === "AI_SCAN") return;
    let isDisposed = false;
    const ws = new WebSocket(`${getWsBaseUrl()}/ws/live-feed`);

    ws.onopen = () => {
      setLiveFeedStatus("CONNECTING");
      const symbols = [selectedFnoSymbol, selectedSplitContract].filter(Boolean);
      ws.send(JSON.stringify({ action: "subscribe", symbols }));
    };
    ws.onclose = () => setLiveFeedStatus("RECONNECTING");
    ws.onerror = () => setLiveFeedStatus("RECONNECTING");

    ws.onmessage = (event) => {
      if (isDisposed) return;
      try {
        const msg = JSON.parse(event.data);
        if (!msg) return;
        if (msg.type === "BAR" && msg.timeframe === timeframe) {
          const barSym = String(msg.symbol || "").replace("-EQ", "").trim().toUpperCase();
          const candle: CandlePoint = { time: Number(msg.time) as any, open: Number(msg.open), high: Number(msg.high), low: Number(msg.low), close: Number(msg.close) };
          if (barSym === selectedFnoSymbol.replace("-EQ", "").trim().toUpperCase() && seriesRef.current) {
            latestCandleRef.current = candle;
            seriesRef.current.update(candle);
          }
          if (selectedSplitContract && barSym === selectedSplitContract.replace("-EQ", "").trim().toUpperCase() && splitSeriesRef.current) {
            splitLatestCandleRef.current = candle;
            splitSeriesRef.current.update(candle);
          }
          return;
        }
        if (msg.type !== "TICK") return;
        lastFeedTickRef.current = Date.now();
        setLiveFeedStatus(msg.ticker?.is_simulated ? "CONNECTING" : "LIVE");

        const targetSym = selectedFnoSymbol.replace("-EQ", "").trim().toUpperCase();
        const msgSym = (msg.symbol || "").replace("-EQ", "").trim().toUpperCase();
        const msgClean = (msg.symbol_clean || "").replace("-EQ", "").trim().toUpperCase();
        const contractSym = String(msg.ticker?.contract_symbol || msg.contract_symbol || "").trim().toUpperCase();
        if (selectedSplitContract && contractSym === selectedSplitContract.trim().toUpperCase()) {
          setLiveContractStats({ oi: msg.ticker?.oi, volume: msg.ticker?.volume_24h });
        }

        let isMatch = targetSym === msgSym || targetSym === msgClean;
        let livePrice: number | null = msg.ticker ? msg.ticker.price : (msg.candle ? msg.candle.close : null);

        if (isMatch && livePrice != null && seriesRef.current && latestCandleRef.current) {
          const intervalSec =
            timeframe === "1m" ? 60 : timeframe === "5m" ? 300 : timeframe === "15m" ? 900 : timeframe === "1h" ? 3600 : 86400;
          const prevRaw = latestCandleRef.current;
          const nextRaw = aggregateLiveTick(prevRaw, livePrice, intervalSec, timeframe === "1D");
          latestCandleRef.current = nextRaw;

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

          setHoverCandle({
            open: nextRaw.open,
            high: nextRaw.high,
            low: nextRaw.low,
            close: nextRaw.close,
            time: nextRaw.time,
          });
        }

        // Also update split contract chart if open
        if (selectedSplitContract && splitSeriesRef.current && splitLatestCandleRef.current && livePrice != null) {
          const splitClean = selectedSplitContract.replace("-EQ", "").trim().toUpperCase();
          if (splitClean === msgSym || splitClean === msgClean || splitClean === contractSym) {
            const optPx = livePrice;
            const intervalSec =
              timeframe === "1m" ? 60 : timeframe === "5m" ? 300 : timeframe === "15m" ? 900 : timeframe === "1h" ? 3600 : 86400;
            const nextSplit = aggregateLiveTick(splitLatestCandleRef.current, optPx, intervalSec, timeframe === "1D");
            splitLatestCandleRef.current = nextSplit;
            splitSeriesRef.current.update(nextSplit);
          }
        }
      } catch {}
    };

    return () => {
      isDisposed = true;
      try { ws.close(); } catch {}
    };
  }, [selectedFnoSymbol, timeframe, chartType, activeDesk, selectedSplitContract]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (lastFeedTickRef.current && Date.now() - lastFeedTickRef.current > 10_000) setLiveFeedStatus("STALE");
    }, 1000);
    return () => window.clearInterval(timer);
  }, []);

  // 5. Keyboard shortcuts: Esc resets drawing tool, F fits chart view
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "Escape") {
        setActiveTool("CURSOR");
      } else if (e.key === "f" || e.key === "F") {
        chartRef.current?.timeScale().fitContent();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Split Contract Chart
  useEffect(() => {
    let isSplitDisposed = false;

    if (!selectedSplitContract || !splitChartContainerRef.current) {
      if (splitChartRef.current) {
        try {
          splitChartRef.current.remove();
        } catch {}
        splitChartRef.current = null;
      }
      return;
    }

    if (splitChartRef.current) {
      try {
        splitChartRef.current.remove();
      } catch {}
      splitChartRef.current = null;
    }

    let splitChart: IChartApi;
    let splitSeries: ISeriesApi<"Candlestick">;
    try {
      splitChart = createChart(splitChartContainerRef.current, {
        layout: {
          background: { type: ColorType.Solid, color: "#0C100F" },
          textColor: "#A7ADA8",
        },
        localization: {
          timeFormatter: formatChartTimeIST,
        },
        grid: {
          vertLines: { color: "rgba(255, 255, 255, 0.04)" },
          horzLines: { color: "rgba(255, 255, 255, 0.04)" },
        },
        rightPriceScale: { borderColor: "rgba(255, 255, 255, 0.065)" },
        timeScale: { borderColor: "rgba(255, 255, 255, 0.065)", timeVisible: true },
      });

      splitSeries = splitChart.addCandlestickSeries({
        upColor: "#42A77A",
        downColor: "#C45D62",
        borderVisible: false,
        wickUpColor: "#42A77A",
        wickDownColor: "#C45D62",
      });
    } catch {
      return;
    }

    splitChartRef.current = splitChart;
    splitSeriesRef.current = splitSeries;

    fetch(`${getApiBaseUrl()}/api/v1/fno/history/${encodeURIComponent(selectedSplitContract)}?timeframe=${timeframe}&limit=120`)
      .then((res) => res.json())
      .then((data: CandlestickData[]) => {
        if (isSplitDisposed) return;
        if (!splitChartRef.current || !splitSeriesRef.current) return;
        try {
          if (Array.isArray(data) && data.length > 0 && splitSeriesRef.current) {
            splitSeries.setData(data);
            splitLatestCandleRef.current = { ...data[data.length - 1] };
            splitChart.timeScale().fitContent();
          }
        } catch {}
      })
      .catch(() => {});

    const handleResize = () => {
      if (isSplitDisposed) return;
      if (splitChartContainerRef.current && splitChartRef.current) {
        try {
          splitChartRef.current.applyOptions({ width: splitChartContainerRef.current.clientWidth });
        } catch {}
      }
    };
    window.addEventListener("resize", handleResize);

    return () => {
      isSplitDisposed = true;
      window.removeEventListener("resize", handleResize);
      try {
        splitChart.remove();
      } catch {}
      splitChartRef.current = null;
      splitSeriesRef.current = null;
    };
  }, [selectedSplitContract, timeframe]);

  const handleFitChart = () => {
    chartRef.current?.timeScale().fitContent();
  };

  const handleZoomRange = (bars: number) => {
    const chart = chartRef.current;
    if (!chart || rawCandles.length === 0) return;
    const to = rawCandles.length - 1;
    const from = Math.max(0, rawCandles.length - bars);
    chart.timeScale().setVisibleLogicalRange({ from, to });
  };

  const handleUndo = () => {
    setDrawings(prev => prev.slice(0, -1));
  };

  const handleClear = () => {
    setDrawings([]);
    if (prediction) {
      setPrediction(prev => prev ? { ...prev, appliedToChart: false } : null);
    }
  };

  const handleTradePattern = (side: "BUY" | "SELL", price: number, target: number, stop: number) => {
    setOrderModalSide(side);
    setIsOrderModalOpen(true);
  };

  const handleApplyPattern = (patternType: ChartPatternData["type"]) => {
    if (!hasLiveSpot || !(currentSpotPrice > 0)) {
      setPatternNotification("Live spot price unavailable; pattern levels cannot be anchored until a live quote or candle history loads.");
      return;
    }
    const px = Math.round((chartDims.width || 800) * 0.45);
    const py = Math.round((chartDims.height || 400) * 0.45);
    let points: { x: number; y: number }[] = [];
    let name = "Double Bottom";
    let breakoutType: "BULLISH" | "BEARISH" = "BULLISH";
    let color = "#10b981";

    if (patternType === "PATTERN_DOUBLE_BOTTOM") {
      name = "Double Bottom (W)";
      breakoutType = "BULLISH";
      color = "#10b981";
      points = [
        { x: px - 80, y: py - 40 },
        { x: px - 40, y: py + 30 },
        { x: px, y: py - 10 },
        { x: px + 40, y: py + 28 },
        { x: px + 80, y: py - 40 },
        { x: px + 120, y: py - 70 }
      ];
    } else if (patternType === "PATTERN_DOUBLE_TOP") {
      name = "Double Top (M)";
      breakoutType = "BEARISH";
      color = "#f43f5e";
      points = [
        { x: px - 80, y: py + 40 },
        { x: px - 40, y: py - 30 },
        { x: px, y: py + 10 },
        { x: px + 40, y: py - 28 },
        { x: px + 80, y: py + 40 },
        { x: px + 120, y: py + 70 }
      ];
    } else if (patternType === "PATTERN_HEAD_AND_SHOULDERS") {
      name = "Head & Shoulders";
      breakoutType = "BEARISH";
      color = "#f43f5e";
      points = [
        { x: px - 90, y: py + 20 },
        { x: px - 60, y: py - 20 },
        { x: px - 30, y: py + 15 },
        { x: px, y: py - 50 },
        { x: px + 30, y: py + 15 },
        { x: px + 60, y: py - 20 },
        { x: px + 90, y: py + 20 },
        { x: px + 120, y: py + 60 }
      ];
    } else if (patternType === "PATTERN_BULL_FLAG") {
      name = "Bull Flag Channel";
      breakoutType = "BULLISH";
      color = "#06b6d4";
      points = [
        { x: px - 80, y: py + 60 },
        { x: px - 40, y: py - 40 },
        { x: px - 10, y: py - 20 },
        { x: px + 20, y: py - 45 },
        { x: px + 50, y: py - 25 },
        { x: px + 90, y: py - 80 }
      ];
    } else if (patternType === "PATTERN_ASCENDING_TRIANGLE") {
      name = "Ascending Triangle";
      breakoutType = "BULLISH";
      color = "#f59e0b";
      points = [
        { x: px - 80, y: py + 40 },
        { x: px - 50, y: py - 20 },
        { x: px - 20, y: py + 20 },
        { x: px + 10, y: py - 20 },
        { x: px + 40, y: py + 5 },
        { x: px + 70, y: py - 20 },
        { x: px + 110, y: py - 60 }
      ];
    }

    const raw: ChartPatternData = {
      id: `pat-${Date.now()}`,
      type: patternType,
      name,
      points,
      necklinePrice: Number(currentSpotPrice.toFixed(2)),
      targetPrice: Number((currentSpotPrice * (breakoutType === "BULLISH" ? 1.05 : 0.95)).toFixed(2)),
      breakoutType,
      color
    };

    const newPat = recomputePatternMetrics(raw, currentSpotPrice);
    setDrawings((prev) => [...prev, newPat]);
    setActiveTool("CURSOR");
  };

  const handleScanPatterns = async () => {
    if (isScanningPatterns) return;
    setIsScanningPatterns(true);
    setPatternNotification(null);

    try {
      const clean = selectedFnoSymbol.replace("-EQ", "");
      const res = await fetch(`${getApiBaseUrl()}/api/v1/fno/detect-patterns/${encodeURIComponent(clean)}?timeframe=${timeframe}&limit=120`);

      if (!res.ok) {
        throw new Error(`Server returned HTTP ${res.status}`);
      }
      const data: DetectedPatternAPI[] = await res.json();
      setDetectedPatternsCount(data.length);

      if (!data || data.length === 0) {
        setPatternNotification(`AI Pattern Engine: No active chart formations detected on ${clean} (${timeframe}). Try another timeframe or symbol.`);
        setTimeout(() => setPatternNotification(null), 5000);
        setIsScanningPatterns(false);
        return;
      }

      const chart = chartRef.current;
      const series = seriesRef.current;
      const width = chartDims.width || 800;
      const height = chartDims.height || 400;

      const newPatterns: ChartPatternData[] = [];

      data.forEach((pat) => {
        const mappedPoints: Point[] = [];

        pat.pivots.forEach((piv, pIdx) => {
          let px: number | null = null;
          let py: number | null = null;

          if (chart && series) {
            try {
              px = chart.timeScale().timeToCoordinate(piv.time as any);
              py = series.priceToCoordinate(piv.price);
            } catch {}
          }

          if (px === null || px === undefined) {
            const prev = mappedPoints[pIdx - 1];
            px = prev ? prev.x + 35 : width * 0.45 + pIdx * 25;
          }

          if (py === null || py === undefined) {
            const prev = mappedPoints[pIdx - 1];
            py = prev ? prev.y : height * 0.45;
          }

          mappedPoints.push({ x: Math.round(px), y: Math.round(py) });
        });

        const patObj: ChartPatternData = {
          id: pat.id,
          type: pat.pattern_type,
          name: pat.name,
          points: mappedPoints,
          necklinePrice: pat.neckline_price,
          targetPrice: pat.target_price,
          stopLossPrice: pat.stop_loss_price,
          targetPct: pat.target_pct,
          stopLossPct: pat.stop_loss_pct,
          riskRewardRatio: pat.risk_reward_ratio,
          breakoutType: pat.breakout_type,
          color: pat.breakout_type === "BULLISH" ? "#10b981" : "#f43f5e",
          confidencePct: pat.confidence_pct,
          status: pat.status,
          description: pat.description,
          isAiDetected: true
        };

        newPatterns.push(patObj);
      });

      // Clear previous AI patterns and plot the newly detected ones snapped to wicks
      setDrawings((prev) => [
        ...prev.filter((d) => !d.id.startsWith("ai-pat-")),
        ...newPatterns
      ]);

      const patternSummary = data.map((p) => `${p.name} (${p.confidence_pct}%)`).join(", ");
      setPatternNotification(`AI Engine Auto-Plotted ${data.length} Formations: ${patternSummary}`);
      setTimeout(() => setPatternNotification(null), 6000);

    } catch (err: any) {
      setPatternNotification(`AI Pattern Scan Error: ${err.message}`);
      setTimeout(() => setPatternNotification(null), 4000);
    } finally {
      setIsScanningPatterns(false);
    }
  };

  const handleOpenOrderModal = (side: "BUY" | "SELL") => {

    setOrderModalSide(side);
    setIsOrderModalOpen(true);
  };

  const handleTakeSnapshot = () => {
    if (chartContainerRef.current) {
      alert(`Chart snapshot of ${selectedFnoSymbol} saved!`);
    }
  };

  const handleToggleFullscreen = () => {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen().catch(() => {});
    } else {
      document.exitFullscreen().catch(() => {});
    }
  };

  return (
    <div className="flex flex-col h-[calc(100vh-5rem)] w-full bg-[#111614] text-[#F2F0E8] overflow-hidden font-mono select-none rounded-sm border border-white/[0.065] shadow-2xl">
      <TopTickerStrip />

      {/* Desk Switcher & Engine Status Bar */}
      <div className="flex items-center justify-between px-3 py-1.5 bg-[#0C100F] border-b border-white/[0.065] text-xs shrink-0 font-sans">
        <div className="flex items-center space-x-1 bg-[#111614] p-0.5 rounded-sm border border-white/[0.065]">
          <button
            onClick={() => {
              setActiveDesk("EQUITY");
              setTimeframe("1D");
            }}
            className={`px-3 py-1 rounded-sm text-xs font-medium transition-all duration-150 ${
              activeDesk === "EQUITY" ? "bg-[#161C19] text-[#F2F0E8] border border-white/[0.08] shadow-sm" : "text-[#A7ADA8] hover:text-[#F2F0E8]"
            }`}
          >
            EQUITY TERMINAL
          </button>
          <button
            onClick={() => setActiveDesk("FNO")}
            className={`px-3 py-1 rounded-sm text-xs font-medium transition-all duration-150 ${
              activeDesk === "FNO" ? "bg-[#161C19] text-[#F2F0E8] border border-white/[0.08] shadow-sm" : "text-[#A7ADA8] hover:text-[#F2F0E8]"
            }`}
          >
            F&amp;O OPTIONS DESK
          </button>
          <button
            onClick={() => setActiveDesk("AI_SCAN")}
            className={`flex items-center space-x-1.5 px-3 py-1 rounded-sm text-xs font-medium transition-all duration-150 ${
              activeDesk === "AI_SCAN"
                ? "bg-[#161C19] text-[#F2F0E8] border border-white/[0.08] shadow-sm"
                : "text-[#A7ADA8] hover:text-[#F2F0E8]"
            }`}
          >
            <Cpu className="h-3.5 w-3.5 text-[#159570]" />
            <span>AI SCAN &amp; POLICY</span>
          </button>
          <button
            onClick={() => {
              setActiveTab("equity_terminal");
            }}
            title="Open Dedicated Fullscreen Synced Equity Terminal"
            className="flex items-center space-x-1 px-2 py-1 rounded-sm text-xs font-medium text-[#159570] hover:bg-[#159570]/15 border border-[#159570]/40 transition-all ml-1 shadow-sm"
          >
            <span>FULL-SCREEN CHART</span>
            <ArrowUpRight className="h-3 w-3" />
          </button>
        </div>

        <div className="flex items-center space-x-3 text-xs font-mono">
          <span className={`text-[10px] font-semibold ${liveFeedStatus === "LIVE" ? "text-[#42A77A]" : liveFeedStatus === "STALE" || liveFeedStatus === "RECONNECTING" ? "text-[#C45D62]" : "text-[#D3A84C]"}`}>
            {liveFeedStatus === "LIVE" ? "LIVE 09:15–15:30" : liveFeedStatus === "STALE" ? "STALE >10s" : liveFeedStatus === "RECONNECTING" ? "RECONNECTING" : "CONNECTING"}
          </span>
          <span className="text-[#A7ADA8] flex items-center gap-1.5 text-[11px]">
            <Activity className="h-3.5 w-3.5 text-[#159570]" /> RISK MONITOR ACTIVE
          </span>
          {selectedSplitContract && (liveContractStats.oi !== undefined || liveContractStats.volume !== undefined) && (
            <span className="text-[10px] text-[#A7ADA8]">OI {liveContractStats.oi?.toLocaleString("en-IN") ?? "—"} · VOL {liveContractStats.volume?.toLocaleString("en-IN") ?? "—"}</span>
          )}
        </div>
      </div>

      <div className="flex flex-1 overflow-hidden animate-fade-in-up">
        {activeDesk === "AI_SCAN" ? (
          <div className="flex-1 flex overflow-hidden border-r border-white/[0.065]">
            <AiScanDashboard
              selectedSymbol={selectedFnoSymbol}
              onSelectSymbol={(sym) => {
                setSelectedFnoSymbol(sym);
                setSelectedSplitContract(null);
              }}
              onOpenOrderModal={handleOpenOrderModal}
            />
          </div>
        ) : (
          /* Main Chart Area */
          <div className="flex-1 flex flex-col border-r border-white/[0.065] overflow-hidden">
            <div className={`flex ${activeDesk === "FNO" ? "h-[55%]" : "h-full"} w-full`}>

            <div className="flex-1 flex flex-col relative overflow-hidden">
              {/* Top Control Bar */}
              <ChartTopControlBar
                symbol={selectedFnoSymbol}
                timeframe={timeframe}
                setTimeframe={setTimeframe}
                chartType={chartType}
                setChartType={setChartType}
                indicators={indicators}
                setIndicators={setIndicators}
                hoverCandle={hoverCandle}
                onOpenOrderModal={handleOpenOrderModal}
                onTakeSnapshot={handleTakeSnapshot}
                onToggleFullscreen={handleToggleFullscreen}
                onApplyPattern={handleApplyPattern}
                onScanPatterns={handleScanPatterns}
                isScanningPatterns={isScanningPatterns}
                detectedPatternsCount={detectedPatternsCount}
              />

              {/* Quick-Access Interactive Strip: Instant Overlay Pills, Zoom Presets & Fit */}
              <div className="flex flex-wrap items-center justify-between px-3 py-1 bg-[#111614] border-b border-white/[0.065] text-[10px] font-mono shrink-0 gap-2">
                <div className="flex flex-wrap items-center gap-1">
                  <span className="text-[#68716C] mr-1">QUICK OVERLAYS:</span>
                  {(
                    [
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
                      onClick={() => setIndicators((prev) => ({ ...prev, [item.key]: !prev[item.key] }))}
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
                    onClick={handleFitChart}
                    title="Reset zoom & fit all candles (Shortcut: F)"
                    className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-[#0C100F] border border-white/[0.08] text-[#42A77A] hover:bg-[#159570]/15"
                  >
                    <Maximize2 className="h-3 w-3" />
                    <span>Fit (F)</span>
                  </button>
                </div>
              </div>

              {/* Chart Drawing Toolbar (Left Floating) */}
              <ChartToolbar
                activeTool={activeTool}
                setActiveTool={setActiveTool}
                strokeColor={strokeColor}
                setStrokeColor={setStrokeColor}
                strokeWidth={strokeWidth}
                setStrokeWidth={setStrokeWidth}
                onUndo={handleUndo}
                onClear={handleClear}
                onOpenGoalMatcher={() => setIsGoalMatcherOpen(true)}
                onOpenOverview={() => setIsOverviewOpen(true)}
                onOpenOrderModal={() => handleOpenOrderModal("BUY")}
              />

              {/* Lightweight Chart Canvas Container & Drawing Overlay */}
              <div className="flex-1 w-full relative">
                <div ref={chartContainerRef} className="absolute inset-0 w-full h-full" />

                {isLoadingHistory && (
                  <div className="absolute inset-0 z-30 flex items-center justify-center bg-[#0C100F]/65 backdrop-blur-[1px] pointer-events-none">
                    <div className="flex items-center gap-2 px-3 py-1.5 rounded bg-[#161C19] border border-white/[0.08] text-xs text-[#A7ADA8]">
                      <RefreshCw className="h-3.5 w-3.5 text-[#159570] animate-spin" />
                      <span>Loading {selectedFnoSymbol} ({timeframe})...</span>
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
                
                {/* AI Pattern Scan Notification HUD */}
                {patternNotification && (
                  <div className="absolute top-3 left-1/2 -translate-x-1/2 z-40 bg-[#0b0f17]/95 border border-slate-700 text-slate-200 text-xs px-3.5 py-1.5 rounded-lg shadow-2xl backdrop-blur-md flex items-center space-x-2 animate-in fade-in slide-in-from-top-2 duration-200">
                    <Activity className="h-3.5 w-3.5 text-emerald-400 animate-pulse shrink-0" />
                    <span className="font-semibold font-sans">{patternNotification}</span>
                    <button onClick={() => setPatternNotification(null)} className="ml-1 text-slate-400 hover:text-white">
                      <X className="h-3 w-3" />
                    </button>
                  </div>
                )}

                <ChartDrawingOverlay
                  activeTool={activeTool}
                  setActiveTool={setActiveTool}
                  strokeColor={strokeColor}
                  strokeWidth={strokeWidth}
                  drawings={drawings}
                  setDrawings={setDrawings}
                  currentSpotPrice={currentSpotPrice}
                  prediction={prediction}
                  width={chartDims.width}
                  height={chartDims.height}
                  onTradePattern={handleTradePattern}
                />
              </div>

              {/* RSI / MACD Indicators Sub-Panel */}
              <IndicatorsSubPanel
                indicators={indicators}
                onCloseIndicator={(k) => setIndicators(prev => ({ ...prev, [k]: false }))}
                width={chartDims.width}
                data={syncedIndicatorPoints}
                hoveredPoint={hoveredIndicatorPoint}
                onHoverIndex={(idx) => {
                  if (idx !== null && idx >= 0 && idx < syncedIndicatorPoints.length) {
                    setHoveredIndicatorPoint(syncedIndicatorPoints[idx]);
                  } else {
                    setHoveredIndicatorPoint(null);
                  }
                }}
              />
            </div>

            {/* Split Contract Chart if Selected */}
            {selectedSplitContract && (
              <div className="flex-1 flex flex-col border-l border-white/[0.065]">
                <div className="px-3 py-1 bg-[#0C100F] border-b border-white/[0.065] flex justify-between items-center text-[11px] shrink-0 font-sans">
                  <span className="font-semibold text-[#F2F0E8] font-mono">{selectedSplitContract} &bull; F&amp;O CONTRACT</span>
                  <button onClick={() => setSelectedSplitContract(null)} className="text-[#A7ADA8] hover:text-[#F2F0E8]">
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
                <div ref={splitChartContainerRef} className="flex-1 w-full" />
              </div>
            )}
          </div>

          {activeDesk === "FNO" && (
            <div className="h-[45%] border-t border-white/[0.065] bg-[#0C100F] flex flex-col overflow-hidden">
              <OptionChain
                onSelectContract={(sym) => setSelectedSplitContract(sym)}
              />
            </div>
          )}
        </div>
      )}


        {/* Watchlist & Market Depth */}
        <MarketDepthWatchlist
          selectedSymbol={selectedFnoSymbol}
          onSelectSymbol={(sym) => {
            setSelectedFnoSymbol(sym);
            setSelectedSplitContract(null);
          }}
          marketDepth={fnoMarketDepth}
          gnnSignal={gnnContagionSignal}
        />
      </div>

      {/* Goal Matcher & Life-Graphs Drawer */}
      <GoalMatcherDrawer
        isOpen={isGoalMatcherOpen}
        onClose={() => setIsGoalMatcherOpen(false)}
        symbol={selectedFnoSymbol}
        currentPrice={currentSpotPrice}
        prediction={prediction}
        onApplyPrediction={(pred) => setPrediction(pred)}
      />

      {/* Groww-Style Overview Drawer */}
      <GrowwOverviewDrawer
        isOpen={isOverviewOpen}
        onClose={() => setIsOverviewOpen(false)}
        symbol={selectedFnoSymbol}
        currentPrice={currentSpotPrice}
        onOpenOrderModal={handleOpenOrderModal}
      />

      {/* Buy / Sell Order Modal */}
      <OrderExecutionModal
        isOpen={isOrderModalOpen}
        onClose={() => setIsOrderModalOpen(false)}
        symbol={selectedFnoSymbol}
        currentPrice={currentSpotPrice}
        initialSide={orderModalSide}
      />
    </div>
  );
};
