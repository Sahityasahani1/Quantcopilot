import { create } from "zustand";
import { 
  PortfolioSummary, 
  GNNRiskPayload, 
  ConnectionStatus, 
  ActiveTab, 
  MarketTicker, 
  IndianMarketTicker,
  MarketStatus,
  Position,
  PositionInput,
  OptionChainPayload,
  OptionExpiryItem,
  MarketDepth,
  GNNContagionSignal,
  CustomerProfile,
  LiveYfinanceQuote,
  CustomerAuthResponse,
  CustomerLivePortfolioResponse
} from "../types";
import { getApiBaseUrl, getWsBaseUrl } from "../lib/api";

const PORTFOLIO_STORAGE_KEY = "quantcopilot_user_portfolio_positions_v1";
const WATCHLIST_STORAGE_KEY = "quantcopilot_user_watchlist_v1";
const CUSTOMER_STORAGE_KEY = "quantcopilot_active_customer_v1";

interface PortfolioStoreState {
  activeTab: ActiveTab;
  connectionStatus: ConnectionStatus;
  portfolio: PortfolioSummary;
  gnnRisk: GNNRiskPayload;
  tickers: Record<string, MarketTicker>;
  indianTickers: Record<string, IndianMarketTicker>;
  marketStatus: MarketStatus | null;
  selectedSectorFilter: string;
  selectedHistorySymbol: string | null;
  selectedFnoSymbol: string;
  selectedSplitContract: string | null;
  fnoOptionChain: OptionChainPayload | null;
  fnoExpiries: OptionExpiryItem[];
  fnoMarketDepth: MarketDepth | null;
  gnnContagionSignal: GNNContagionSignal | null;
  isSimulatedFeed: boolean;
  feedDataSource: string;
  isAddPositionOpen: boolean;
  isImportModalOpen: boolean;
  
  // Custom Customer Database & Yahoo Finance Live Sync State
  currentCustomer: CustomerProfile | null;
  availableCustomers: CustomerProfile[];
  isCustomerLoginModalOpen: boolean;
  isLiveSyncing: boolean;
  lastLiveSyncTime: string | null;
  liveQuotes: Record<string, LiveYfinanceQuote>;
  
  setActiveTab: (tab: ActiveTab) => void;
  setConnectionStatus: (status: ConnectionStatus) => void;
  setSelectedSectorFilter: (sector: string) => void;
  setSelectedHistorySymbol: (symbol: string | null) => void;
  setSelectedFnoSymbol: (symbol: string) => void;
  setSelectedSplitContract: (symbol: string | null) => void;
  setFnoOptionChain: (chain: OptionChainPayload | null) => void;
  setFnoExpiries: (expiries: OptionExpiryItem[]) => void;
  setFnoMarketDepth: (depth: MarketDepth | null) => void;
  setGNNContagionSignal: (signal: GNNContagionSignal | null) => void;
  setIsAddPositionOpen: (open: boolean) => void;
  setIsImportModalOpen: (open: boolean) => void;
  setMarketStatus: (status: MarketStatus) => void;
  
  // Customer Auth & Sync Actions
  setIsCustomerLoginModalOpen: (open: boolean) => void;
  setCurrentCustomer: (customer: CustomerProfile | null) => void;
  fetchCustomerProfiles: () => Promise<void>;
  loginCustomer: (identifier: string, password: string) => Promise<{ success: boolean; message: string }>;
  registerCustomer: (name: string, email: string, password: string, capital?: number, tier?: string) => Promise<{ success: boolean; message: string }>;
  logoutCustomer: () => void;
  refreshCustomerPortfolioLive: (customerId?: string) => Promise<void>;
  
  updatePortfolio: (summary: Partial<PortfolioSummary>) => void;
  updateGNNRisk: (payload: GNNRiskPayload) => void;
  updateTicker: (ticker: MarketTicker) => void;
  updateIndianTicker: (ticker: IndianMarketTicker) => void;
  setIndianTickers: (tickers: IndianMarketTicker[], isSimulated?: boolean, dataSource?: string) => void;
  fetchMarketData: () => Promise<void>;
  fetchPortfolioSummary: () => Promise<void>;
  initLiveFeed: () => void;
  fetchFnoExpiries: (symbol: string) => Promise<OptionExpiryItem[]>;
  fetchFnoChain: (symbol: string, expiry?: string) => Promise<void>;
  fetchFnoDepth: (symbol: string) => Promise<void>;
  fetchGnnSignals: () => Promise<void>;
  fetchGnnRiskMetrics: () => Promise<void>;
  
  watchlist: string[];
  addToWatchlist: (symbol: string) => void;
  removeFromWatchlist: (symbol: string) => void;
  hydrateFromStorage: () => void;
  fetchSavedPositionsFromBackend: () => Promise<void>;

  addPosition: (pos: PositionInput) => void;
  applyOmsFill: (fill: {
    symbol: string;
    side: "BUY" | "SELL";
    quantity: number;
    price: number;
    leverage?: number;
  }) => void;
  deletePosition: (symbol: string) => void;
  clearPortfolio: () => void;
  importPortfolioPositions: (positions: PositionInput[]) => void;
}

const DEFAULT_INDIAN_TICKERS_DATA: Record<string, IndianMarketTicker> = {};

const calculatePortfolioMetrics = (
  positions: Position[],
  currentTickers: Record<string, IndianMarketTicker>,
  cashOrPrev: number | PortfolioSummary = 500000,
  cumulativeRealized: number = 0,
  prevSummary?: PortfolioSummary
): PortfolioSummary => {
  const prevPortfolio = prevSummary ?? (typeof cashOrPrev === "object" ? cashOrPrev : undefined);
  const customCash = typeof cashOrPrev === "number" ? cashOrPrev : 500000;
  let totalInvested = 0;
  let netExposure = 0;
  let grossExposure = 0;
  let totalUnrealized = 0;
  let totalDayPnl = 0;
  let totalPositionRealized = 0;

  positions.forEach((p) => {
    const symClean = p.symbol.replace("-EQ", "");
    const marketTicker = currentTickers[symClean] || currentTickers[p.symbol];
    const markPrice = marketTicker ? marketTicker.price : p.current_price;
    const prevClose = marketTicker && marketTicker.prev_close 
      ? marketTicker.prev_close 
      : (markPrice / (1 + ((marketTicker?.change_24h || 0) / 100)));

    const mult = p.side === "LONG" ? 1 : -1;
    const leverage = p.leverage || 1.0;
    const positionInvested = p.entry_price * p.quantity;
    const positionCurrent = markPrice * p.quantity * mult * leverage;
    const positionGross = markPrice * p.quantity * leverage;
    const positionUnrealized = (markPrice - p.entry_price) * p.quantity * mult * leverage;
    const positionDayPnl = (markPrice - prevClose) * p.quantity * mult * leverage;

    totalInvested += positionInvested;
    netExposure += positionCurrent;
    grossExposure += positionGross;
    totalUnrealized += positionUnrealized;
    totalDayPnl += positionDayPnl;
    totalPositionRealized += (p.realized_pnl || 0);
  });

  const finalRealized = Number((cumulativeRealized + totalPositionRealized).toFixed(2));
  const totalEquity = Number((customCash + finalRealized + totalUnrealized).toFixed(2));
  const dailyPnl = Number(totalDayPnl.toFixed(2));
  
  const prevDayPortfolioValue = grossExposure - dailyPnl;
  const dailyPct = prevDayPortfolioValue > 0 ? Number(((dailyPnl / prevDayPortfolioValue) * 100).toFixed(2)) : 0;
  
  const marginUsage = totalEquity > 0 ? Math.min(100, Math.max(0, Number(((grossExposure / (totalEquity * 4)) * 100).toFixed(1)))) : 0;

  return {
    total_equity: totalEquity,
    realized_pnl: typeof cashOrPrev === "object" ? cashOrPrev.realized_pnl : finalRealized,
    unrealized_pnl: Number(totalUnrealized.toFixed(2)),
    daily_pnl: dailyPnl,
    daily_pnl_percentage: dailyPct,
    net_exposure: Number(netExposure.toFixed(2)),
    margin_usage: marginUsage,
    sharpe_ratio: prevPortfolio?.sharpe_ratio ?? 0.0,
    var_99: prevPortfolio?.var_99 ?? 0.0,
    cvar_99: prevPortfolio?.cvar_99,
    parametric_var_99: prevPortfolio?.parametric_var_99,
    cornish_fisher_var_99: prevPortfolio?.cornish_fisher_var_99,
    insufficient_history: prevPortfolio?.insufficient_history ?? (positions.length === 0),
    data_source: prevPortfolio?.data_source,
    positions: positions.map(p => {
      const symClean = p.symbol.replace("-EQ", "");
      const marketTicker = currentTickers[symClean] || currentTickers[p.symbol];
      const curPrice = marketTicker ? marketTicker.price : p.current_price;
      const mult = p.side === "LONG" ? 1 : -1;
      return {
        ...p,
        current_price: curPrice,
        unrealized_pnl: Number(((curPrice - p.entry_price) * p.quantity * mult * (p.leverage || 1.0)).toFixed(2))
      };
    })
  };
};

const DEFAULT_WATCHLIST: string[] = [
  "RELIANCE",
  "TCS",
  "HDFCBANK",
  "INFY",
  "TATAMOTORS",
  "SBIN",
  "ICICIBANK",
  "ITC"
];

const getSavedPositions = (): Position[] => {
  if (typeof window !== "undefined") {
    try {
      const saved = localStorage.getItem(PORTFOLIO_STORAGE_KEY);
      if (saved) {
        const parsed = JSON.parse(saved);
        if (Array.isArray(parsed)) return parsed;
      }
    } catch {}
  }
  return [];
};

const getSavedWatchlist = (): string[] => {
  if (typeof window !== "undefined") {
    try {
      const saved = localStorage.getItem(WATCHLIST_STORAGE_KEY);
      if (saved) {
        const parsed = JSON.parse(saved);
        if (Array.isArray(parsed) && parsed.length > 0) return parsed;
      }
    } catch {}
  }
  return DEFAULT_WATCHLIST;
};

const saveWatchlist = (watchlist: string[]) => {
  if (typeof window !== "undefined") {
    try {
      localStorage.setItem(WATCHLIST_STORAGE_KEY, JSON.stringify(watchlist));
    } catch {}
  }
};

const getSavedAuthToken = (): string | null => {
  if (typeof window !== "undefined") {
    try {
      const custStr = localStorage.getItem(CUSTOMER_STORAGE_KEY);
      if (custStr) {
        const cust = JSON.parse(custStr);
        return cust.auth_token || null;
      }
    } catch {}
  }
  return null;
};

const syncPositionsToBackend = async (positions: Position[], customerId?: string) => {
  if (typeof window === "undefined") return;
  try {
    const baseUrl = getApiBaseUrl();
    const endpoint = customerId 
      ? `${baseUrl}/api/v1/portfolio/customer/${customerId}/sync-positions`
      : `${baseUrl}/api/v1/portfolio/sync-positions`;

    const token = getSavedAuthToken();
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }

    await fetch(endpoint, {
      method: "POST",
      headers,
      body: JSON.stringify({
        positions: positions.map(p => ({
          symbol: p.symbol,
          quantity: p.quantity,
          entry_price: p.entry_price,
          current_price: p.current_price,
          unrealized_pnl: p.unrealized_pnl,
          realized_pnl: p.realized_pnl,
          side: p.side,
          leverage: p.leverage
        }))
      })
    });
  } catch {}
};

const savePositions = (positions: Position[], customerId?: string) => {
  if (typeof window !== "undefined") {
    try {
      localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify(positions));
    } catch {}
  }
  syncPositionsToBackend(positions, customerId);
};

let liveFeedSocket: WebSocket | null = null;
let reconnectTimer: any = null;

export const usePortfolioStore = create<PortfolioStoreState>((set, get) => ({
  activeTab: "fno_terminal",
  connectionStatus: "CONNECTED",
  selectedSectorFilter: "ALL",
  selectedHistorySymbol: null,
  selectedFnoSymbol: "NIFTY 50",
  selectedSplitContract: null,
  fnoOptionChain: null,
  fnoExpiries: [],
  fnoMarketDepth: null,
  gnnContagionSignal: null,
  isSimulatedFeed: false,
  feedDataSource: "initializing",
  isAddPositionOpen: false,
  isImportModalOpen: false,
  marketStatus: null,
  watchlist: DEFAULT_WATCHLIST,
  
  // Custom Customer Database & Yahoo Finance State
  currentCustomer: null,
  availableCustomers: [],
  isCustomerLoginModalOpen: false,
  isLiveSyncing: false,
  lastLiveSyncTime: null,
  liveQuotes: {},

  portfolio: calculatePortfolioMetrics([], DEFAULT_INDIAN_TICKERS_DATA),
  
  gnnRisk: {
    timestamp: new Date().toISOString(),
    overall_system_risk: 0.0,
    regime_classification: "INITIALIZING",
    nodes: [],
    adjacency_matrix: []
  },
  
  tickers: {},
  indianTickers: DEFAULT_INDIAN_TICKERS_DATA,
  
  setActiveTab: (tab: ActiveTab) => set({ activeTab: tab }),
  setConnectionStatus: (status: ConnectionStatus) => set({ connectionStatus: status }),
  setSelectedSectorFilter: (sector: string) => set({ selectedSectorFilter: sector }),
  setSelectedHistorySymbol: (symbol: string | null) => set({ selectedHistorySymbol: symbol }),
  setSelectedFnoSymbol: (symbol: string) => set({ selectedFnoSymbol: symbol }),
  setSelectedSplitContract: (symbol: string | null) => set({ selectedSplitContract: symbol }),
  setFnoOptionChain: (chain: OptionChainPayload | null) => set({ fnoOptionChain: chain }),
  setFnoExpiries: (expiries: OptionExpiryItem[]) => set({ fnoExpiries: expiries }),
  setFnoMarketDepth: (depth: MarketDepth | null) => set({ fnoMarketDepth: depth }),
  setGNNContagionSignal: (signal: GNNContagionSignal | null) => set({ gnnContagionSignal: signal }),
  setIsAddPositionOpen: (open: boolean) => set({ isAddPositionOpen: open }),
  setIsImportModalOpen: (open: boolean) => set({ isImportModalOpen: open }),
  setMarketStatus: (status: MarketStatus) => set({ marketStatus: status }),
  
  // Custom Customer Actions
  setIsCustomerLoginModalOpen: (open: boolean) => set({ isCustomerLoginModalOpen: open }),
  setCurrentCustomer: (customer: CustomerProfile | null) => set({ currentCustomer: customer }),

  fetchCustomerProfiles: async () => {
    try {
      const baseUrl = getApiBaseUrl();
      const res = await fetch(`${baseUrl}/api/v1/portfolio/customer/profiles`);
      if (res.ok) {
        const data: CustomerProfile[] = await res.json();
        set({ availableCustomers: data });
      }
    } catch (err) {
      console.warn("Failed to fetch customer profiles:", err);
    }
  },

  loginCustomer: async (identifier: string, password: string) => {
    try {
      const baseUrl = getApiBaseUrl();
      const res = await fetch(`${baseUrl}/api/v1/portfolio/customer/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ identifier, password })
      });
      const data: CustomerAuthResponse = await res.json();
      
      if (res.ok && data.customer && data.portfolio) {
        const custWithToken: CustomerProfile = {
          ...data.customer,
          auth_token: data.auth_token || data.customer.auth_token
        };
        if (typeof window !== "undefined") {
          localStorage.setItem(CUSTOMER_STORAGE_KEY, JSON.stringify(custWithToken));
          localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify(data.portfolio.positions));
        }
        set({
          currentCustomer: custWithToken,
          portfolio: data.portfolio,
          liveQuotes: data.live_quotes || {},
          lastLiveSyncTime: new Date().toLocaleTimeString(),
          isCustomerLoginModalOpen: false
        });
        return { success: true, message: data.message };
      } else {
        return { success: false, message: data.message || "Authentication failed" };
      }
    } catch (err: any) {
      return { success: false, message: err.message || "Failed to reach backend server" };
    }
  },

  registerCustomer: async (name: string, email: string, password: string, capital: number = 500000, tier: string = "PRO_QUANT") => {
    try {
      const baseUrl = getApiBaseUrl();
      const res = await fetch(`${baseUrl}/api/v1/portfolio/customer/register`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, email, password, initial_capital: capital, account_tier: tier })
      });
      const data: CustomerAuthResponse = await res.json();
      
      if (res.ok && data.customer) {
        const custWithToken: CustomerProfile = {
          ...data.customer,
          auth_token: data.auth_token || data.customer.auth_token
        };
        if (typeof window !== "undefined") {
          localStorage.setItem(CUSTOMER_STORAGE_KEY, JSON.stringify(custWithToken));
          if (data.portfolio) {
            localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify(data.portfolio.positions));
          }
        }
        set({
          currentCustomer: custWithToken,
          portfolio: data.portfolio || calculatePortfolioMetrics([], get().indianTickers, capital, 0),
          isCustomerLoginModalOpen: false
        });
        get().fetchCustomerProfiles();
        return { success: true, message: data.message };
      } else {
        return { success: false, message: data.message || "Registration failed" };
      }
    } catch (err: any) {
      return { success: false, message: err.message || "Registration connection error" };
    }
  },

  logoutCustomer: () => {
    if (typeof window !== "undefined") {
      localStorage.removeItem(CUSTOMER_STORAGE_KEY);
      localStorage.removeItem(PORTFOLIO_STORAGE_KEY);
    }
    set({
      currentCustomer: null,
      portfolio: calculatePortfolioMetrics([], get().indianTickers),
      liveQuotes: {},
      lastLiveSyncTime: null,
      isLiveSyncing: false
    });
  },

  refreshCustomerPortfolioLive: async (customerId?: string) => {
    const cid = customerId || get().currentCustomer?.customer_id;
    if (!cid) return;
    set({ isLiveSyncing: true });
    try {
      const baseUrl = getApiBaseUrl();
      const res = await fetch(`${baseUrl}/api/v1/portfolio/customer/${cid}/live?refresh_live=true`);
      if (res.ok) {
        const data: CustomerLivePortfolioResponse = await res.json();
        set((state) => ({
          currentCustomer: state.currentCustomer ? { ...state.currentCustomer, total_equity: data.summary.total_equity, cash_balance: data.customer.cash_balance } : data.customer,
          portfolio: data.summary,
          liveQuotes: data.live_quotes,
          lastLiveSyncTime: new Date().toLocaleTimeString(),
          isLiveSyncing: false
        }));
        if (typeof window !== "undefined") {
          localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify(data.summary.positions));
        }
      }
    } catch (err) {
      console.warn("Failed to refresh live customer portfolio:", err);
    } finally {
      set({ isLiveSyncing: false });
    }
  },

  updatePortfolio: (summary: Partial<PortfolioSummary>) =>
    set((state) => ({ portfolio: { ...state.portfolio, ...summary } })),
  updateGNNRisk: (payload: GNNRiskPayload) => set({ gnnRisk: payload }),
  updateTicker: (ticker: MarketTicker) =>
    set((state) => ({ tickers: { ...state.tickers, [ticker.symbol]: ticker } })),
  
  updateIndianTicker: (ticker: IndianMarketTicker) => {
    set((state) => {
      const symClean = ticker.symbol.replace("-EQ", "");
      const normalised = { ...ticker, symbol: symClean };
      const updatedMap = { ...state.indianTickers, [symClean]: normalised };
      const cash = state.currentCustomer ? state.currentCustomer.cash_balance : 500000;
      const updatedPortfolio = calculatePortfolioMetrics(state.portfolio.positions, updatedMap, cash, state.portfolio.realized_pnl || 0, state.portfolio);
      return { 
        indianTickers: updatedMap,
        portfolio: updatedPortfolio,
        isSimulatedFeed: Boolean(ticker.is_simulated ?? state.isSimulatedFeed),
        feedDataSource: ticker.data_source || state.feedDataSource,
      };
    });
  },
  
  setIndianTickers: (tickers: IndianMarketTicker[], isSimulated?: boolean, dataSource?: string) => {
    set((state) => {
      const map: Record<string, IndianMarketTicker> = {};
      tickers.forEach((t) => {
        const symClean = t.symbol.replace("-EQ", "");
        map[symClean] = { ...t, symbol: symClean };
      });
      const cash = state.currentCustomer ? state.currentCustomer.cash_balance : 500000;
      const updatedPortfolio = calculatePortfolioMetrics(state.portfolio.positions, map, cash, state.portfolio.realized_pnl || 0, state.portfolio);
      return { 
        indianTickers: map,
        portfolio: updatedPortfolio,
        isSimulatedFeed: isSimulated ?? tickers.some((t) => Boolean(t.is_simulated)),
        feedDataSource: dataSource || state.feedDataSource,
      };
    });
  },

  fetchPortfolioSummary: async () => {
    try {
      const res = await fetch(`${getApiBaseUrl()}/api/v1/portfolio/summary`);
      if (res.ok) {
        const data: PortfolioSummary = await res.json();
        set((state) => ({
          portfolio: {
            ...state.portfolio,
            realized_pnl: data.realized_pnl,
            sharpe_ratio: data.sharpe_ratio,
            var_99: data.var_99,
            cvar_99: data.cvar_99,
            parametric_var_99: data.parametric_var_99,
            cornish_fisher_var_99: data.cornish_fisher_var_99,
            insufficient_history: data.insufficient_history,
            data_source: data.data_source,
          }
        }));
      }
    } catch {}
  },

  fetchMarketData: async () => {
    try {
      const baseUrl = getApiBaseUrl();
      let res = await fetch(`${baseUrl}/api/v1/nse/tickers`);
      if (!res.ok) {
        res = await fetch(`${baseUrl}/api/v1/market/tickers`);
      }
      if (res.ok) {
        const data = await res.json();
        if (data.tickers && Array.isArray(data.tickers)) {
          get().setIndianTickers(data.tickers, Boolean(data.is_simulated), data.data_source);
        }
        if (data.market_status) {
          get().setMarketStatus(data.market_status);
        }
      }
    } catch {}
  },

  initLiveFeed: () => {
    if (typeof window === "undefined") return;
    if (liveFeedSocket && (liveFeedSocket.readyState === WebSocket.OPEN || liveFeedSocket.readyState === WebSocket.CONNECTING)) {
      return;
    }

    try {
      const wsUrl = `${getWsBaseUrl()}/ws/live-feed`;
      liveFeedSocket = new WebSocket(wsUrl);

      liveFeedSocket.onopen = () => {
        set({ connectionStatus: "CONNECTED" });
        liveFeedSocket?.send(JSON.stringify({ action: "subscribe", symbols: ["*"] }));
      };

      liveFeedSocket.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "INITIAL_SNAPSHOT" && Array.isArray(msg.tickers)) {
            get().setIndianTickers(msg.tickers, Boolean(msg.is_simulated), msg.data_source);
          } else if (msg.type === "TICK" || msg.event === "TICK") {
            const mStatus = get().marketStatus;
            if (mStatus && !mStatus.is_market_open) {
              return;
            }
            const tickData = msg.ticker || msg.data;
            if (tickData) {
              get().updateIndianTicker(tickData);
            }
          } else if (msg.type === "MARKET_STATUS" || msg.event === "MARKET_STATUS" || msg.type === "HEARTBEAT") {
            const statusData = msg.market_status || msg.data;
            if (statusData) {
              get().setMarketStatus(statusData);
            }
          }
        } catch {}
      };

      liveFeedSocket.onclose = () => {
        set({ connectionStatus: "DISCONNECTED" });
        clearTimeout(reconnectTimer);
        reconnectTimer = setTimeout(() => {
          get().initLiveFeed();
        }, 5000);
      };

      liveFeedSocket.onerror = () => {
        set({ connectionStatus: "ERROR" });
      };
    } catch {
      set({ connectionStatus: "ERROR" });
    }
  },

  fetchFnoExpiries: async (symbol: string) => {
    try {
      const res = await fetch(`${getApiBaseUrl()}/api/v1/fno/expiries/${encodeURIComponent(symbol)}`);
      if (res.ok) {
        const data = await res.json();
        const exps: OptionExpiryItem[] = Array.isArray(data.expiries) ? data.expiries : [];
        get().setFnoExpiries(exps);
        return exps;
      }
    } catch {}
    return [];
  },

  fetchFnoChain: async (symbol: string, expiry?: string) => {
    try {
      const qs = expiry ? `?expiry=${encodeURIComponent(expiry)}` : "";
      const res = await fetch(`${getApiBaseUrl()}/api/v1/fno/chain/${encodeURIComponent(symbol)}${qs}`);
      if (res.ok) {
        const data = await res.json();
        set({ fnoOptionChain: data });
      }
    } catch {}
  },

  fetchFnoDepth: async (symbol: string) => {
    try {
      const baseUrl = getApiBaseUrl();
      const res = await fetch(`${baseUrl}/api/v1/fno/depth/${encodeURIComponent(symbol)}`);
      if (res.ok) {
        const data = await res.json();
        set({ fnoMarketDepth: data });
      }
    } catch {}
  },

  fetchGnnSignals: async () => {
    try {
      const baseUrl = getApiBaseUrl();
      const res = await fetch(`${baseUrl}/api/v1/fno/gnn-signals`);
      if (res.ok) {
        const data = await res.json();
        set({ gnnContagionSignal: data });
      }
    } catch {}
  },

  fetchGnnRiskMetrics: async () => {
    try {
      const baseUrl = getApiBaseUrl();
      const res = await fetch(`${baseUrl}/api/v1/portfolio/risk/gnn-metrics`);
      if (res.ok) {
        const data = await res.json();
        set({ gnnRisk: data });
      }
    } catch {}
  },

  addPosition: (pos: PositionInput) => {
    if (!pos || !pos.symbol || !pos.quantity || pos.quantity <= 0 || !pos.entry_price || pos.entry_price <= 0) {
      return;
    }
    const custId = get().currentCustomer?.customer_id;
    set((state) => {
      const symClean = pos.symbol.trim().toUpperCase().replace("-EQ", "");
      const ticker = state.indianTickers[symClean] || state.indianTickers[pos.symbol];
      const curPrice = ticker ? ticker.price : pos.entry_price;
      const leverage = Math.max(1.0, pos.leverage || 1.0);
      const side = (pos.side || "LONG").toUpperCase() as "LONG" | "SHORT";

      // Match existing position for this symbol
      const existingIdx = state.portfolio.positions.findIndex(
        p => p.symbol.trim().toUpperCase().replace("-EQ", "") === symClean
      );

      let updatedPositions = [...state.portfolio.positions];
      let cumulativeRealized = state.portfolio.realized_pnl || 0;

      if (existingIdx === -1) {
        // Brand new position
        const mult = side === "LONG" ? 1 : -1;
        const pnl = Number(((curPrice - pos.entry_price) * pos.quantity * mult * leverage).toFixed(2));
        const newPos: Position = {
          symbol: symClean,
          quantity: pos.quantity,
          entry_price: pos.entry_price,
          current_price: curPrice,
          unrealized_pnl: pnl,
          realized_pnl: 0,
          side: side,
          leverage: leverage
        };
        updatedPositions = [newPos, ...updatedPositions];
      } else {
        const existing = updatedPositions[existingIdx];

        if (existing.side === side) {
          // Adding to position in the same direction: safe weighted average entry price
          const totalQty = existing.quantity + pos.quantity;
          const avgEntry = totalQty > 0
            ? Number((((existing.entry_price * existing.quantity) + (pos.entry_price * pos.quantity)) / totalQty).toFixed(2))
            : pos.entry_price;
          const mult = side === "LONG" ? 1 : -1;
          const updatedPnl = Number(((curPrice - avgEntry) * totalQty * mult * leverage).toFixed(2));

          updatedPositions[existingIdx] = {
            ...existing,
            quantity: totalQty,
            entry_price: avgEntry,
            current_price: curPrice,
            unrealized_pnl: updatedPnl,
            leverage: leverage
          };
        } else {
          // Opposing side: position netting / closing / flipping
          const mult = existing.side === "LONG" ? 1 : -1;
          const closedQty = Math.min(existing.quantity, pos.quantity);
          const realizedDelta = Number(((pos.entry_price - existing.entry_price) * closedQty * mult * (existing.leverage || 1.0)).toFixed(2));

          if (pos.quantity < existing.quantity) {
            // Partial close (trim)
            const remainingQty = existing.quantity - pos.quantity;
            const updatedUnrealized = Number(((curPrice - existing.entry_price) * remainingQty * mult * (existing.leverage || 1.0)).toFixed(2));
            updatedPositions[existingIdx] = {
              ...existing,
              quantity: remainingQty,
              current_price: curPrice,
              unrealized_pnl: updatedUnrealized,
              realized_pnl: Number(((existing.realized_pnl || 0) + realizedDelta).toFixed(2))
            };
          } else if (pos.quantity === existing.quantity) {
            // Full close: remove position and fold all realized P&L into cumulative
            cumulativeRealized = Number((cumulativeRealized + (existing.realized_pnl || 0) + realizedDelta).toFixed(2));
            updatedPositions = updatedPositions.filter((_, idx) => idx !== existingIdx);
          } else {
            // Position flip: close old position, open leftover quantity in new direction
            cumulativeRealized = Number((cumulativeRealized + (existing.realized_pnl || 0) + realizedDelta).toFixed(2));
            const excessQty = pos.quantity - existing.quantity;
            const newMult = side === "LONG" ? 1 : -1;
            const newPnl = Number(((curPrice - pos.entry_price) * excessQty * newMult * leverage).toFixed(2));

            updatedPositions[existingIdx] = {
              symbol: symClean,
              quantity: excessQty,
              entry_price: pos.entry_price,
              current_price: curPrice,
              unrealized_pnl: newPnl,
              realized_pnl: 0,
              side: side,
              leverage: leverage
            };
          }
        }
      }

      savePositions(updatedPositions, custId);

      const cash = state.currentCustomer ? state.currentCustomer.cash_balance : 500000;
      return {
        portfolio: calculatePortfolioMetrics(updatedPositions, state.indianTickers, cash, cumulativeRealized)
      };
    });
  },

  applyOmsFill: (fill) => {
    set((state) => {
      const sym = fill.symbol.replace("-EQ", "").toUpperCase();
      const ticker = state.indianTickers[sym] || state.indianTickers[fill.symbol];
      const markPrice = ticker ? ticker.price : fill.price;
      const leverage = fill.leverage || 1.0;
      const qty = Math.abs(fill.quantity);
      if (qty <= 0) return state;

      const existing = state.portfolio.positions.find((p) => p.symbol === sym);
      const existingSigned = existing
        ? existing.side === "LONG"
          ? existing.quantity
          : -existing.quantity
        : 0;
      const fillSigned = fill.side === "BUY" ? qty : -qty;
      const nextSigned = existingSigned + fillSigned;
      const opposite = Boolean(existing) && existingSigned !== 0 && fillSigned * existingSigned < 0;

      let realized = existing?.realized_pnl ?? 0;
      if (existing && opposite) {
        const closedQty = Math.min(Math.abs(existingSigned), Math.abs(fillSigned));
        const direction = existingSigned > 0 ? 1 : -1;
        realized += (fill.price - existing.entry_price) * closedQty * direction * leverage;
      }

      const positions = state.portfolio.positions.filter((p) => p.symbol !== sym);

      if (Math.abs(nextSigned) > 1e-9) {
        let entry = fill.price;
        if (existing) {
          if (!opposite) {
            entry =
              (existing.entry_price * Math.abs(existingSigned) + fill.price * Math.abs(fillSigned)) /
              (Math.abs(existingSigned) + Math.abs(fillSigned));
          } else if (Math.abs(fillSigned) < Math.abs(existingSigned)) {
            entry = existing.entry_price;
          }
        }
        const mult = nextSigned > 0 ? 1 : -1;
        const unrealized = (markPrice - entry) * Math.abs(nextSigned) * mult * leverage;
        positions.unshift({
          symbol: sym,
          quantity: Math.abs(nextSigned),
          entry_price: Number(entry.toFixed(2)),
          current_price: markPrice,
          unrealized_pnl: Number(unrealized.toFixed(2)),
          realized_pnl: Number(realized.toFixed(2)),
          side: nextSigned > 0 ? "LONG" : "SHORT",
          leverage,
        });
      }

      savePositions(positions);
      const summary = calculatePortfolioMetrics(positions, state.indianTickers, state.portfolio);
      return {
        portfolio: {
          ...summary,
          realized_pnl: Number(
            positions.reduce((sum, p) => sum + (p.realized_pnl || 0), 0).toFixed(2),
          ),
        },
      };
    });
  },

  deletePosition: (symbol: string) => {
    const custId = get().currentCustomer?.customer_id;
    const cleanSym = symbol.trim().toUpperCase().replace("-EQ", "");
    set((state) => {
      const deleted = state.portfolio.positions.find(
        p => p.symbol.trim().toUpperCase().replace("-EQ", "") === cleanSym
      );
      const retainedRealized = deleted ? (deleted.realized_pnl || 0) : 0;
      const newCumulativeRealized = Number(((state.portfolio.realized_pnl || 0) + retainedRealized).toFixed(2));
      const filtered = state.portfolio.positions.filter(
        p => p.symbol.trim().toUpperCase().replace("-EQ", "") !== cleanSym
      );
      savePositions(filtered, custId);

      if (custId) {
        const baseUrl = getApiBaseUrl();
        const token = getSavedAuthToken();
        const headers: Record<string, string> = {};
        if (token) headers["Authorization"] = `Bearer ${token}`;
        fetch(`${baseUrl}/api/v1/portfolio/customer/${custId}/positions/${cleanSym}`, { method: "DELETE", headers }).catch(() => {});
      } else {
        const baseUrl = getApiBaseUrl();
        fetch(`${baseUrl}/api/v1/portfolio/positions/${cleanSym}`, { method: "DELETE" }).catch(() => {});
      }

      const cash = state.currentCustomer ? state.currentCustomer.cash_balance : 500000;
      return {
        portfolio: calculatePortfolioMetrics(filtered, state.indianTickers, cash, newCumulativeRealized)
      };
    });
  },
  clearPortfolio: () => {
    const custId = get().currentCustomer?.customer_id;
    savePositions([], custId);

    if (custId) {
      const baseUrl = getApiBaseUrl();
      const token = getSavedAuthToken();
      const headers: Record<string, string> = {};
      if (token) headers["Authorization"] = `Bearer ${token}`;
      fetch(`${baseUrl}/api/v1/portfolio/customer/${custId}/clear`, { method: "POST", headers }).catch(() => {});
    } else {
      const baseUrl = getApiBaseUrl();
      fetch(`${baseUrl}/api/v1/portfolio/positions/clear`, { method: "POST" }).catch(() => {});
    }

    set((state) => {
      const cash = state.currentCustomer ? state.currentCustomer.cash_balance : 500000;
      return {
        portfolio: calculatePortfolioMetrics([], state.indianTickers, cash, 0)
      };
    });
  },

  importPortfolioPositions: (imported: PositionInput[]) => {
    const custId = get().currentCustomer?.customer_id;
    set((state) => {
      const valid = imported.filter(pos => pos && pos.symbol && pos.quantity > 0 && pos.entry_price > 0);
      const newPositions: Position[] = valid.map(pos => {
        const symClean = pos.symbol.trim().toUpperCase().replace("-EQ", "");
        const ticker = state.indianTickers[symClean] || state.indianTickers[pos.symbol];
        const curPrice = ticker ? ticker.price : pos.entry_price;
        const leverage = Math.max(1.0, pos.leverage || 1.0);
        const side = (pos.side || "LONG").toUpperCase() as "LONG" | "SHORT";
        const mult = side === "LONG" ? 1 : -1;
        const pnl = Number(((curPrice - pos.entry_price) * pos.quantity * mult * leverage).toFixed(2));
        return {
          symbol: symClean,
          quantity: pos.quantity,
          entry_price: pos.entry_price,
          current_price: curPrice,
          unrealized_pnl: pnl,
          realized_pnl: 0,
          side: side,
          leverage: leverage
        };
      });

      savePositions(newPositions, custId);

      const cash = state.currentCustomer ? state.currentCustomer.cash_balance : 500000;
      return {
        portfolio: calculatePortfolioMetrics(newPositions, state.indianTickers, cash, 0)
      };
    });
  },

  addToWatchlist: (symbol: string) => {
    const clean = symbol.trim().toUpperCase().replace("-EQ", "");
    set((state) => {
      if (state.watchlist.includes(clean)) return state;
      const updated = [clean, ...state.watchlist];
      saveWatchlist(updated);
      return { watchlist: updated };
    });
  },

  removeFromWatchlist: (symbol: string) => {
    const clean = symbol.trim().toUpperCase().replace("-EQ", "");
    set((state) => {
      const updated = state.watchlist.filter(s => s !== clean);
      saveWatchlist(updated);
      return { watchlist: updated };
    });
  },

  hydrateFromStorage: () => {
    if (typeof window !== "undefined") {
      const savedWatchlist = getSavedWatchlist();
      set({ watchlist: savedWatchlist });

      // Fetch customer profiles list
      get().fetchCustomerProfiles();

      // Check if user previously logged in
      const savedCustStr = localStorage.getItem(CUSTOMER_STORAGE_KEY);
      if (savedCustStr) {
        try {
          const parsedCust: CustomerProfile = JSON.parse(savedCustStr);
          set({ currentCustomer: parsedCust });
          get().refreshCustomerPortfolioLive(parsedCust.customer_id);
          return;
        } catch {}
      }

    }
  },

  fetchSavedPositionsFromBackend: async () => {
    try {
      const custId = get().currentCustomer?.customer_id;
      if (custId) await get().refreshCustomerPortfolioLive(custId);
    } catch {}
  }
}));
