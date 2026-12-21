/**
 * QuantCopilot AI - Precision Technical Indicators & Synchronized Equity Engine
 * Vectorized indicator mathematics matching institutional standards:
 * Wilder's RSI, EMA, SMA, MACD, Bollinger Bands, Session VWAP, SuperTrend, and Heikin Ashi.
 */

export interface CandlePoint {
  time: any;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number;
}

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
  vwap: number;
  supertrend: number;
  supertrendDir: 1 | -1;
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

function getISTDayKey(time: any): string {
  if (typeof time === "number") {
    const ms = time < 1e11 ? time * 1000 : time;
    return new Date(ms).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  }
  return String(time).slice(0, 10);
}

/**
 * Session-anchored VWAP (resets per IST trading session for intraday bars)
 */
export function calculateVWAP(candles: CandlePoint[]): number[] {
  const vwap: number[] = new Array(candles.length).fill(0);
  if (candles.length === 0) return vwap;

  let cumPV = 0;
  let cumVol = 0;
  let prevDay = "";

  for (let i = 0; i < candles.length; i++) {
    const c = candles[i];
    const dayKey = getISTDayKey(c.time);
    if (i > 0 && dayKey !== prevDay) {
      cumPV = 0;
      cumVol = 0;
    }
    prevDay = dayKey;
    const typical = (c.high + c.low + c.close) / 3;
    const vol = Math.max(1, c.volume ?? 1);
    cumPV += typical * vol;
    cumVol += vol;
    vwap[i] = cumVol > 0 ? cumPV / cumVol : typical;
  }
  return vwap;
}

/**
 * SuperTrend (ATR-10, Multiplier=3.0)
 */
export function calculateSuperTrend(
  candles: CandlePoint[],
  period: number = 10,
  multiplier: number = 3.0
): { values: number[]; directions: Array<1 | -1> } {
  const n = candles.length;
  const values: number[] = new Array(n).fill(0);
  const directions: Array<1 | -1> = new Array(n).fill(1);
  if (n === 0) return { values, directions };

  const tr: number[] = new Array(n).fill(0);
  for (let i = 0; i < n; i++) {
    const c = candles[i];
    if (i === 0) {
      tr[i] = c.high - c.low;
    } else {
      const prevClose = candles[i - 1].close;
      tr[i] = Math.max(c.high - c.low, Math.abs(c.high - prevClose), Math.abs(c.low - prevClose));
    }
  }

  const atr: number[] = new Array(n).fill(0);
  let trSum = 0;
  for (let i = 0; i < n; i++) {
    if (i < period) {
      trSum += tr[i];
      atr[i] = trSum / (i + 1);
    } else {
      atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period;
    }
  }

  let finalUpper = 0;
  let finalLower = 0;
  let dir: 1 | -1 = 1;

  for (let i = 0; i < n; i++) {
    const c = candles[i];
    const hl2 = (c.high + c.low) / 2;
    const basicUpper = hl2 + multiplier * atr[i];
    const basicLower = hl2 - multiplier * atr[i];

    if (i === 0) {
      finalUpper = basicUpper;
      finalLower = basicLower;
      dir = c.close >= hl2 ? 1 : -1;
    } else {
      const prevClose = candles[i - 1].close;
      finalUpper = basicUpper < finalUpper || prevClose > finalUpper ? basicUpper : finalUpper;
      finalLower = basicLower > finalLower || prevClose < finalLower ? basicLower : finalLower;

      if (dir === 1 && c.close < finalLower) {
        dir = -1;
      } else if (dir === -1 && c.close > finalUpper) {
        dir = 1;
      }
    }
    directions[i] = dir;
    values[i] = dir === 1 ? finalLower : finalUpper;
  }

  return { values, directions };
}

/**
 * Heikin Ashi Candlestick transformation
 */
export function computeHeikinAshi(candles: CandlePoint[]): CandlePoint[] {
  const haData: CandlePoint[] = [];
  for (let i = 0; i < candles.length; i++) {
    const cur = candles[i];
    const prevHa = i > 0 ? haData[i - 1] : cur;
    const haClose = (cur.open + cur.high + cur.low + cur.close) / 4;
    const haOpen = i === 0 ? (cur.open + cur.close) / 2 : (prevHa.open + prevHa.close) / 2;
    const haHigh = Math.max(cur.high, haOpen, haClose);
    const haLow = Math.min(cur.low, haOpen, haClose);
    haData.push({
      time: cur.time,
      open: Number(haOpen.toFixed(2)),
      high: Number(haHigh.toFixed(2)),
      low: Number(haLow.toFixed(2)),
      close: Number(haClose.toFixed(2)),
      volume: cur.volume,
    });
  }
  return haData;
}

/**
 * Aggregate a live price tick onto the latest OHLC candle without leaking old O/H/L across new bars.
 */
export function aggregateLiveTick(
  prevCandle: CandlePoint,
  livePrice: number,
  intervalSec: number,
  isDaily: boolean,
  nowSec: number = Math.floor(Date.now() / 1000)
): CandlePoint {
  const px = Number(livePrice.toFixed(2));
  if (isDaily) {
    return {
      time: prevCandle.time,
      open: prevCandle.open,
      high: Number(Math.max(prevCandle.high, px).toFixed(2)),
      low: Number(Math.min(prevCandle.low, px).toFixed(2)),
      close: px,
      volume: prevCandle.volume,
    };
  }
  const bucketTime = Math.floor(nowSec / intervalSec) * intervalSec;
  const prevNumTime = typeof prevCandle.time === "number" ? prevCandle.time : bucketTime;
  if (bucketTime > prevNumTime) {
    return {
      time: bucketTime,
      open: px,
      high: px,
      low: px,
      close: px,
      volume: 0,
    };
  }
  return {
    time: prevNumTime,
    open: prevCandle.open,
    high: Number(Math.max(prevCandle.high, px).toFixed(2)),
    low: Number(Math.min(prevCandle.low, px).toFixed(2)),
    close: px,
    volume: prevCandle.volume,
  };
}

/**
 * Format timestamp or date string cleanly in IST (Asia/Kolkata)
 */
export function formatPointDate(time: any): string {
  if (typeof time === "number") {
    const ms = time < 1e11 ? time * 1000 : time;
    const d = new Date(ms);
    return d.toLocaleString("en-IN", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }
  if (typeof time === "object" && time !== null) {
    if ("year" in time && "month" in time && "day" in time) {
      return `${String(time.day).padStart(2, "0")}/${String(time.month).padStart(2, "0")}/${time.year}`;
    }
  }
  return String(time);
}

/**
 * Format Lightweight Charts crosshair/axis time labels in IST
 */
export function formatChartTimeIST(time: any): string {
  if (typeof time === "number") {
    const ms = time < 1e11 ? time * 1000 : time;
    return new Date(ms).toLocaleString("en-IN", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }
  return String(time);
}

/**
 * Ingest raw candle series and calculate all indicator points with lookup map
 */
export function computeAllIndicators(
  candles: CandlePoint[]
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
  const sma200Arr = calculateSMAValues(closes, 200);
  const bbObj = calculateBollingerBands(closes, 20, 2);
  const vwapArr = calculateVWAP(candles);
  const stObj = calculateSuperTrend(candles, 10, 3.0);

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
      bbLower: Number(bbObj.lower[i].toFixed(2)),
      vwap: Number(vwapArr[i].toFixed(2)),
      supertrend: Number(stObj.values[i].toFixed(2)),
      supertrendDir: stObj.directions[i],
    };

    points.push(pt);
    timeMap.set(c.time, pt);
    timeMap.set(String(c.time), pt);
    if (typeof c.time === "number") {
      timeMap.set(c.time * 1000, pt);
    }
  }

  return { points, timeMap };
}
