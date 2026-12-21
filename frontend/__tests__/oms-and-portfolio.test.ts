import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, newClientOrderId } from "../lib/oms";
import { usePortfolioStore } from "../store/usePortfolioStore";

describe("Frontend OMS client & portfolio store math", () => {
  beforeEach(() => {
    usePortfolioStore.getState().logoutCustomer();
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

  it("does not request a hard-coded customer portfolio when no account is signed in", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");

    await usePortfolioStore.getState().refreshCustomerPortfolioLive();

    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });

  it("clears live sync state when the customer signs out", () => {
    usePortfolioStore.setState({ lastLiveSyncTime: "10:30:00", isLiveSyncing: true });

    usePortfolioStore.getState().logoutCustomer();

    expect(usePortfolioStore.getState().lastLiveSyncTime).toBeNull();
    expect(usePortfolioStore.getState().isLiveSyncing).toBe(false);
  });
});
