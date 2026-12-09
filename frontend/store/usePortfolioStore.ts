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
  GNNContagionSignal
} from "../types";
import { getApiBaseUrl, getWsBaseUrl } from "../lib/api";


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
  prevPortfolio?: PortfolioSummary
): PortfolioSummary => {
  let totalInvested = 0;
  let totalCurrent = 0;
  let totalDayPnl = 0;

  positions.forEach((p) => {
    const symClean = p.symbol.replace("-EQ", "");
    const marketTicker = currentTickers[symClean] || currentTickers[p.symbol];
    const markPrice = marketTicker ? marketTicker.price : p.current_price;
    const prevClose = marketTicker && marketTicker.prev_close 
      ? marketTicker.prev_close 
      : (markPrice / (1 + ((marketTicker?.change_24h || 0) / 100)));

    const mult = p.side === "LONG" ? 1 : -1;
    const positionInvested = p.entry_price * p.quantity;
    const positionCurrent = markPrice * p.quantity * mult * (p.leverage || 1.0);
    const positionDayPnl = (markPrice - prevClose) * p.quantity * mult * (p.leverage || 1.0);

    totalInvested += positionInvested;
    totalCurrent += positionCurrent;
    totalDayPnl += positionDayPnl;
  });

  const baseCash = 500000;
  const totalUnrealized = totalCurrent - totalInvested;
  const totalEquity = Number((baseCash + totalCurrent).toFixed(2));
  const dailyPnl = Number(totalDayPnl.toFixed(2));
  
  const prevDayPortfolioValue = totalCurrent - dailyPnl;
  const dailyPct = prevDayPortfolioValue > 0 ? Number(((dailyPnl / prevDayPortfolioValue) * 100).toFixed(2)) : 0;
  
  const marginUsage = totalEquity > 0 ? Math.min(100, Number(((totalCurrent / (totalEquity * 4)) * 100).toFixed(1))) : 0;

  return {
    total_equity: totalEquity,
    realized_pnl: prevPortfolio?.realized_pnl ?? 0.0,
    unrealized_pnl: Number(totalUnrealized.toFixed(2)),
    daily_pnl: dailyPnl,
    daily_pnl_percentage: dailyPct,
    net_exposure: Number(totalCurrent.toFixed(2)),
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

const PORTFOLIO_STORAGE_KEY = "quantcopilot_user_portfolio_positions_v1";
const WATCHLIST_STORAGE_KEY = "quantcopilot_user_watchlist_v1";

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
  return []; // Clean slate by default - ZERO pre-fed mock positions!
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

const syncPositionsToBackend = async (positions: Position[]) => {
  if (typeof window === "undefined") return;
  try {
    const baseUrl = getApiBaseUrl();
    await fetch(`${baseUrl}/api/v1/portfolio/sync-positions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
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

const savePositions = (positions: Position[]) => {
  if (typeof window !== "undefined") {
    try {
      localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify(positions));
    } catch {}
  }
  syncPositionsToBackend(positions);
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
      const updatedPortfolio = calculatePortfolioMetrics(state.portfolio.positions, updatedMap, state.portfolio);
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
      const updatedPortfolio = calculatePortfolioMetrics(state.portfolio.positions, map, state.portfolio);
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
      const res = await fetch(`${getApiBaseUrl()}/api/v1/nse/tickers`);

      if (res.ok) {
        const data = await res.json();
        if (data.market_status) {
          get().setMarketStatus(data.market_status);
        }
        if (data.tickers && data.tickers.length > 0) {
          get().setIndianTickers(data.tickers, Boolean(data.is_simulated), data.data_source);
        }
      }
    } catch {}
  },

  initLiveFeed: () => {
    if (typeof window === "undefined") return;
    if (liveFeedSocket && (liveFeedSocket.readyState === WebSocket.OPEN || liveFeedSocket.readyState === WebSocket.CONNECTING)) {
      return;
    }

    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }

    get().setConnectionStatus("CONNECTING");

    try {
      const wsUrl = `${getWsBaseUrl()}/ws/live-feed`;

      liveFeedSocket = new WebSocket(wsUrl);

      liveFeedSocket.onopen = () => {
        get().setConnectionStatus("CONNECTED");
      };

      liveFeedSocket.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data);
          if (data.type === "INITIAL_SNAPSHOT" && Array.isArray(data.tickers)) {
            get().setIndianTickers(data.tickers, Boolean(data.is_simulated), data.data_source);
          } else if (data.type === "TICK" && data.ticker) {
            // When Indian market is closed (Weekend, Post-Close, AMO), do NOT allow prices to change
            const mStatus = get().marketStatus;
            if (mStatus && !mStatus.is_market_open) {
              return;
            }
            get().updateIndianTicker(data.ticker);
          }
        } catch {}
      };

      liveFeedSocket.onerror = () => {
        get().setConnectionStatus("ERROR");
      };

      liveFeedSocket.onclose = () => {
        get().setConnectionStatus("DISCONNECTED");
        liveFeedSocket = null;
        if (!reconnectTimer) {
          reconnectTimer = setTimeout(() => {
            get().initLiveFeed();
          }, 5000);
        }
      };
    } catch {
      get().setConnectionStatus("ERROR");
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
        get().setFnoOptionChain(data);
      }
    } catch {}
  },

  fetchFnoDepth: async (symbol: string) => {
    try {
      const res = await fetch(`${getApiBaseUrl()}/api/v1/fno/depth/${encodeURIComponent(symbol)}`);
      if (res.ok) {
        const data = await res.json();
        get().setFnoMarketDepth(data);
      }
    } catch {}
  },

  fetchGnnSignals: async () => {
    try {
      const res = await fetch(`${getApiBaseUrl()}/api/v1/fno/gnn-signals`);
      if (res.ok) {
        const data = await res.json();
        get().setGNNContagionSignal(data);
      }
    } catch {}
  },


  addPosition: (pos: PositionInput) => {
    set((state) => {
      const symClean = pos.symbol.replace("-EQ", "");
      const ticker = state.indianTickers[symClean] || state.indianTickers[pos.symbol];
      const curPrice = ticker ? ticker.price : pos.entry_price;
      const leverage = pos.leverage || 1.0;
      const mult = pos.side === "LONG" ? 1 : -1;
      const pnl = Number(((curPrice - pos.entry_price) * pos.quantity * mult * leverage).toFixed(2));
      
      const newPos: Position = {
        symbol: symClean,
        quantity: pos.quantity,
        entry_price: pos.entry_price,
        current_price: curPrice,
        unrealized_pnl: pnl,
        realized_pnl: 0,
        side: pos.side,
        leverage: leverage
      };

      const existingIdx = state.portfolio.positions.findIndex(p => p.symbol === symClean && p.side === pos.side);
      let updatedPositions: Position[];
      
      if (existingIdx >= 0) {
        const existing = state.portfolio.positions[existingIdx];
        const totalQty = existing.quantity + pos.quantity;
        const avgEntry = Number((((existing.entry_price * existing.quantity) + (pos.entry_price * pos.quantity)) / totalQty).toFixed(2));
        const updatedPnl = Number(((curPrice - avgEntry) * totalQty * mult * leverage).toFixed(2));
        
        updatedPositions = [...state.portfolio.positions];
        updatedPositions[existingIdx] = {
          ...existing,
          quantity: totalQty,
          entry_price: avgEntry,
          current_price: curPrice,
          unrealized_pnl: updatedPnl
        };
      } else {
        updatedPositions = [newPos, ...state.portfolio.positions];
      }

      savePositions(updatedPositions);

      return {
        portfolio: calculatePortfolioMetrics(updatedPositions, state.indianTickers)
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
    set((state) => {
      const filtered = state.portfolio.positions.filter(p => p.symbol !== symbol);
      savePositions(filtered);
      return {
        portfolio: calculatePortfolioMetrics(filtered, state.indianTickers)
      };
    });
  },
  clearPortfolio: () => {
    savePositions([]);
    set((state) => ({
      portfolio: calculatePortfolioMetrics([], state.indianTickers)
    }));
  },

  importPortfolioPositions: (imported: PositionInput[]) => {
    set((state) => {
      const newPositions: Position[] = imported.map(pos => {
        const symClean = pos.symbol.replace("-EQ", "");
        const ticker = state.indianTickers[symClean] || state.indianTickers[pos.symbol];
        const curPrice = ticker ? ticker.price : pos.entry_price;
        const leverage = pos.leverage || 1.0;
        const mult = pos.side === "LONG" ? 1 : -1;
        const pnl = Number(((curPrice - pos.entry_price) * pos.quantity * mult * leverage).toFixed(2));
        return {
          symbol: symClean,
          quantity: pos.quantity,
          entry_price: pos.entry_price,
          current_price: curPrice,
          unrealized_pnl: pnl,
          realized_pnl: 0,
          side: pos.side,
          leverage: leverage
        };
      });

      savePositions(newPositions);

      return {
        portfolio: calculatePortfolioMetrics(newPositions, state.indianTickers)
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
      const saved = getSavedPositions();
      const savedWatchlist = getSavedWatchlist();
      set((state) => ({
        watchlist: savedWatchlist,
        portfolio: calculatePortfolioMetrics(saved, state.indianTickers)
      }));
    }
  },

  fetchSavedPositionsFromBackend: async () => {
    try {
      const baseUrl = getApiBaseUrl();
      const res = await fetch(`${baseUrl}/api/v1/portfolio/positions`);
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data) && data.length > 0) {
          const currentTickers = get().indianTickers;
          const backendPositions: Position[] = data.map((d: any) => ({
            symbol: d.symbol,
            quantity: d.quantity,
            entry_price: d.entry_price,
            current_price: d.current_price,
            unrealized_pnl: d.unrealized_pnl || 0,
            realized_pnl: d.realized_pnl || 0,
            side: d.side || "LONG",
            leverage: d.leverage || 1.0
          }));
          savePositions(backendPositions);
          set({
            portfolio: calculatePortfolioMetrics(backendPositions, currentTickers)
          });
        }
      }
    } catch {}
  }
}));
