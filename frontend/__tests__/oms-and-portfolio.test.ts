import { beforeEach, describe, expect, it } from "vitest";
import { ApiError, newClientOrderId } from "../lib/oms";
import { usePortfolioStore } from "../store/usePortfolioStore";

describe("Frontend OMS client & portfolio store math", () => {
  beforeEach(() => {
    usePortfolioStore.getState().clearPortfolio();
  });

  it("generates unique idempotency clientOrderIds within API limits", () => {
    const a = newClientOrderId("modal");
    const b = newClientOrderId("modal");
    expect(a).not.toEqual(b);
    expect(a.length).toBeGreaterThanOrEqual(8);
    expect(a.length).toBeLessThanOrEqual(64);
  });

  it("applies OMS fills cleanly across BUY, partial SELL, and flat close", () => {
    const store = usePortfolioStore.getState();

    store.applyOmsFill({
      symbol: "RELIANCE-EQ",
      side: "BUY",
      quantity: 10,
      price: 1400,
      leverage: 1,
    });
    let state = usePortfolioStore.getState();
    expect(state.portfolio.positions).toHaveLength(1);
    expect(state.portfolio.positions[0].symbol).toBe("RELIANCE");
    expect(state.portfolio.positions[0].quantity).toBe(10);
    expect(state.portfolio.positions[0].side).toBe("LONG");

    store.applyOmsFill({
      symbol: "RELIANCE",
      side: "SELL",
      quantity: 4,
      price: 1450,
      leverage: 1,
    });
    state = usePortfolioStore.getState();
    expect(state.portfolio.positions[0].quantity).toBe(6);

    store.applyOmsFill({
      symbol: "RELIANCE",
      side: "SELL",
      quantity: 6,
      price: 1450,
      leverage: 1,
    });
    state = usePortfolioStore.getState();
    expect(state.portfolio.positions).toHaveLength(0);
  });

  it("constructs typed ApiError instances cleanly", () => {
    const err = new ApiError(403, "Trader role is required.");
    expect(err.status).toBe(403);
    expect(err.message).toBe("Trader role is required.");
    expect(err.name).toBe("ApiError");
  });
});
