import { describe, expect, it } from "vitest";
import {
  aggregateLiveTick,
  calculateSuperTrend,
  calculateVWAP,
  computeAllIndicators,
  computeHeikinAshi,
} from "../lib/indicators";

describe("indicators & live bar aggregation", () => {
  it("resets OHLC cleanly when crossing into a new intraday bar", () => {
    const prev = { time: 1700000100, open: 100, high: 105, low: 98, close: 103, volume: 500 };
    const sameBar = aggregateLiveTick(prev, 106, 300, false, 1700000200);
    expect(sameBar.time).toBe(1700000100);
    expect(sameBar.open).toBe(100);
    expect(sameBar.high).toBe(106);
    expect(sameBar.low).toBe(98);
    expect(sameBar.close).toBe(106);

    const nextBar = aggregateLiveTick(prev, 101.5, 300, false, 1700000405);
    expect(nextBar.time).toBe(1700000400);
    expect(nextBar.open).toBe(101.5);
    expect(nextBar.high).toBe(101.5);
    expect(nextBar.low).toBe(101.5);
    expect(nextBar.close).toBe(101.5);
  });

  it("computes Heikin Ashi, session VWAP, SuperTrend, and synced points accurately", () => {
    const candles = Array.from({ length: 30 }, (_, i) => ({
      time: 1700000000 + i * 300,
      open: 100 + i * 0.5,
      high: 102 + i * 0.5,
      low: 99 + i * 0.5,
      close: 101 + i * 0.5,
      volume: 1000 + i * 10,
    }));

    const ha = computeHeikinAshi(candles);
    expect(ha).toHaveLength(30);
    expect(ha[0].close).toBeCloseTo((100 + 102 + 99 + 101) / 4, 2);

    const vwap = calculateVWAP(candles);
    expect(vwap).toHaveLength(30);
    expect(vwap[29]).toBeGreaterThan(100);

    const st = calculateSuperTrend(candles, 10, 3.0);
    expect(st.values).toHaveLength(30);
    expect(st.directions[29]).toBe(1);

    const { points, timeMap } = computeAllIndicators(candles);
    expect(points).toHaveLength(30);
    expect(timeMap.get(candles[10].time)?.vwap).toBeCloseTo(vwap[10], 2);
  });
});
