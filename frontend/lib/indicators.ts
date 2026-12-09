/**
 * QuantCopilot AI - Precision Technical Indicators & Synchronized Equity Engine
 * Vectorized indicator mathematics matching institutional standards (Wilder's RSI, EMA, MACD, Bollinger Bands)
 */

export interface SyncedIndicatorPoint {
  index: number;
  time: any;
  dateStr: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number;
  change: number;
  changePct: number;
  isGreen: boolean;
  rsi: number;
  rsiStatus: "OVERBOUGHT" | "OVERSOLD" | "BULLISH" | "BEARISH" | "NEUTRAL";
  macd: number;
  macdSignal: number;
  macdHist: number;
  macdStatus: "BULLISH_CROSSOVER" | "BEARISH_CROSSOVER" | "POSITIVE" | "NEGATIVE";
  ema9: number;
  ema20: number;
  ema50: number;
  sma200: number;
  bbUpper: number;
  bbMiddle: number;
  bbLower: number;
}

/**
 * Exponential Moving Average (EMA)
 */
export function calculateEMAValues(values: number[], period: number): number[] {
  const result: number[] = new Array(values.length).fill(0);
  if (values.length === 0) return result;

  const k = 2 / (period + 1);
  let prev = values[0];
  result[0] = prev;

  for (let i = 1; i < values.length; i++) {
    const current = values[i] * k + prev * (1 - k);
    result[i] = current;
    prev = current;
  }

  return result;
}

/**
 * Simple Moving Average (SMA)
 */
export function calculateSMAValues(values: number[], period: number): number[] {
  const result: number[] = new Array(values.length).fill(0);
  if (values.length === 0) return result;

  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= period) {
      sum -= values[i - period];
      result[i] = sum / period;
    } else {
      result[i] = sum / (i + 1);
    }
  }

  return result;
}

/**
 * Relative Strength Index (RSI - 14) with Wilder's Smoothing
 */
export function calculateRSI(closes: number[], period: number = 14): number[] {
  const rsi: number[] = new Array(closes.length).fill(50);
  if (closes.length <= 1) return rsi;

  const effectivePeriod = Math.min(period, Math.max(2, closes.length - 1));
  let gains = 0;
  let losses = 0;

  for (let i = 1; i <= effectivePeriod; i++) {
    const diff = closes[i] - closes[i - 1];
    if (diff >= 0) gains += diff;
    else losses += Math.abs(diff);
  }

  let avgGain = gains / effectivePeriod;
  let avgLoss = losses / effectivePeriod;

  rsi[effectivePeriod] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);

  for (let i = effectivePeriod + 1; i < closes.length; i++) {
    const diff = closes[i] - closes[i - 1];
    const gain = diff > 0 ? diff : 0;
    const loss = diff < 0 ? Math.abs(diff) : 0;

    avgGain = (avgGain * (effectivePeriod - 1) + gain) / effectivePeriod;
    avgLoss = (avgLoss * (effectivePeriod - 1) + loss) / effectivePeriod;

    if (avgLoss === 0) {
      rsi[i] = 100;
    } else {
      const rs = avgGain / avgLoss;
      rsi[i] = 100 - 100 / (1 + rs);
    }
  }

  for (let i = 0; i < effectivePeriod; i++) {
    rsi[i] = rsi[effectivePeriod];
  }

  return rsi;
}

/**
 * Moving Average Convergence Divergence (MACD 12, 26, 9)
 */
export function calculateMACD(
  closes: number[],
  fast: number = 12,
  slow: number = 26,
  signal: number = 9
): { macd: number[]; signal: number[]; hist: number[] } {
  const emaFast = calculateEMAValues(closes, fast);
  const emaSlow = calculateEMAValues(closes, slow);
  const macdLine = emaFast.map((f, i) => f - emaSlow[i]);
  const signalLine = calculateEMAValues(macdLine, signal);
  const hist = macdLine.map((m, i) => m - signalLine[i]);

  return { macd: macdLine, signal: signalLine, hist };
}

/**
 * Bollinger Bands (20, 2σ)
 */
export function calculateBollingerBands(
  closes: number[],
  period: number = 20,
  stdMult: number = 2
): { upper: number[]; middle: number[]; lower: number[] } {
  const middle = calculateSMAValues(closes, period);
  const upper: number[] = new Array(closes.length).fill(0);
  const lower: number[] = new Array(closes.length).fill(0);

  for (let i = 0; i < closes.length; i++) {
    const start = Math.max(0, i - period + 1);
    const subset = closes.slice(start, i + 1);
    const mean = middle[i];
    const variance = subset.reduce((acc, val) => acc + Math.pow(val - mean, 2), 0) / subset.length;
    const stdDev = Math.sqrt(variance);

    upper[i] = mean + stdMult * stdDev;
    lower[i] = mean - stdMult * stdDev;
  }

  return { upper, middle, lower };
}

/**
 * Format timestamp or date string cleanly
 */
export function formatPointDate(time: any): string {
  if (typeof time === "number") {
    // Check if seconds or milliseconds
    const ms = time < 1e11 ? time * 1000 : time;
    const d = new Date(ms);
    return d.toLocaleDateString("en-IN", {
      day: "2-digit",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false
    });
  }
  if (typeof time === "object" && time !== null) {
    if ("year" in time && "month" in time && "day" in time) {
      return `${time.day}/${time.month}/${time.year}`;
    }
  }
  return String(time);
}

/**
 * Ingest raw candle series and calculate all indicator points with lookup map
 */
export function computeAllIndicators(
  candles: Array<{
    time: any;
    open: number;
    high: number;
    low: number;
    close: number;
    volume?: number;
  }>
): { points: SyncedIndicatorPoint[]; timeMap: Map<string | number, SyncedIndicatorPoint> } {
  if (!candles || !Array.isArray(candles) || candles.length === 0) {
    return { points: [], timeMap: new Map() };
  }

  const closes = candles.map((c) => c.close);
  const rsiArr = calculateRSI(closes, 14);
  const macdObj = calculateMACD(closes, 12, 26, 9);
  const ema9Arr = calculateEMAValues(closes, 9);
  const ema20Arr = calculateEMAValues(closes, 20);
  const ema50Arr = calculateEMAValues(closes, 50);
  const sma200Arr = calculateSMAValues(closes, Math.min(200, closes.length));
  const bbObj = calculateBollingerBands(closes, 20, 2);

  const points: SyncedIndicatorPoint[] = [];
  const timeMap = new Map<string | number, SyncedIndicatorPoint>();

  for (let i = 0; i < candles.length; i++) {
    const c = candles[i];
    const prevC = i > 0 ? candles[i - 1] : c;
    const change = c.close - prevC.close;
    const changePct = prevC.close > 0 ? (change / prevC.close) * 100 : 0;
    const isGreen = c.close >= c.open;

    const rsiVal = Number(rsiArr[i].toFixed(2));
    let rsiStatus: SyncedIndicatorPoint["rsiStatus"] = "NEUTRAL";
    if (rsiVal >= 70) rsiStatus = "OVERBOUGHT";
    else if (rsiVal <= 30) rsiStatus = "OVERSOLD";
    else if (rsiVal >= 55) rsiStatus = "BULLISH";
    else if (rsiVal <= 45) rsiStatus = "BEARISH";

    const macdVal = Number(macdObj.macd[i].toFixed(2));
    const signalVal = Number(macdObj.signal[i].toFixed(2));
    const histVal = Number(macdObj.hist[i].toFixed(2));

    const prevMacd = i > 0 ? macdObj.macd[i - 1] : macdVal;
    const prevSignal = i > 0 ? macdObj.signal[i - 1] : signalVal;

    let macdStatus: SyncedIndicatorPoint["macdStatus"] = histVal >= 0 ? "POSITIVE" : "NEGATIVE";
    if (prevMacd <= prevSignal && macdVal > signalVal) {
      macdStatus = "BULLISH_CROSSOVER";
    } else if (prevMacd >= prevSignal && macdVal < signalVal) {
      macdStatus = "BEARISH_CROSSOVER";
    }

    const pt: SyncedIndicatorPoint = {
      index: i,
      time: c.time,
      dateStr: formatPointDate(c.time),
      open: Number(c.open.toFixed(2)),
      high: Number(c.high.toFixed(2)),
      low: Number(c.low.toFixed(2)),
      close: Number(c.close.toFixed(2)),
      volume: c.volume,
      change: Number(change.toFixed(2)),
      changePct: Number(changePct.toFixed(2)),
      isGreen,
      rsi: rsiVal,
      rsiStatus,
      macd: macdVal,
      macdSignal: signalVal,
      macdHist: histVal,
      macdStatus,
      ema9: Number(ema9Arr[i].toFixed(2)),
      ema20: Number(ema20Arr[i].toFixed(2)),
      ema50: Number(ema50Arr[i].toFixed(2)),
      sma200: Number(sma200Arr[i].toFixed(2)),
      bbUpper: Number(bbObj.upper[i].toFixed(2)),
      bbMiddle: Number(bbObj.middle[i].toFixed(2)),
      bbLower: Number(bbObj.lower[i].toFixed(2))
    };

    points.push(pt);
    timeMap.set(c.time, pt);
    // Also index numeric string / int versions if needed
    timeMap.set(String(c.time), pt);
    if (typeof c.time === "number") {
      timeMap.set(c.time * 1000, pt);
    }
  }

  return { points, timeMap };
}
