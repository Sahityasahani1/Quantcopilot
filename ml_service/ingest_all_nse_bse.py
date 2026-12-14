"""
QuantCopilot AI - High Performance Indian Stock Market (NSE & BSE) Batch Ingestion Pipeline
"""

import argparse
import os
import io
import json
import time
import logging
import asyncio
from typing import List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests
import yfinance as yf
import asyncpg

# Honour the repo-root .env: local dev Postgres runs on 127.0.0.1:5433 (see run_infra.ps1).
try:
    from pathlib import Path as _Path

    from dotenv import load_dotenv as _load_dotenv

    _load_dotenv(_Path(__file__).resolve().parent.parent / ".env", override=False)
except Exception:  # pragma: no cover - dotenv is optional for these scripts
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

NSE_LIST_URL = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"
KITE_INSTRUMENTS_URL = "https://api.kite.trade/instruments"
DATA_CACHE_DIR = os.path.join(os.path.dirname(__file__), "data_cache")
os.makedirs(DATA_CACHE_DIR, exist_ok=True)

PG_HOST = os.getenv("PG_HOST", "localhost")
PG_PORT = int(os.getenv("PG_PORT", "5432"))
PG_USER = os.getenv("PG_USER", "postgres")
PG_PASSWORD = os.getenv("PG_PASSWORD", "postgres")
PG_DATABASE = os.getenv("PG_DATABASE", "quantcopilot")

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

# Core curated universe for initial fast seeding
CORE_NSE_BSE_UNIVERSE = [
    {"symbol": "RELIANCE", "exchange": "NSE", "scrip_code": "500325", "name": "Reliance Industries Ltd", "sector": "Energy"},
    {"symbol": "TCS", "exchange": "NSE", "scrip_code": "532540", "name": "Tata Consultancy Services Ltd", "sector": "IT Services"},
    {"symbol": "HDFCBANK", "exchange": "NSE", "scrip_code": "500180", "name": "HDFC Bank Ltd", "sector": "Banking"},
    {"symbol": "INFY", "exchange": "NSE", "scrip_code": "500209", "name": "Infosys Ltd", "sector": "IT Services"},
    {"symbol": "ICICIBANK", "exchange": "NSE", "scrip_code": "532174", "name": "ICICI Bank Ltd", "sector": "Banking"},
    {"symbol": "TATAMOTORS", "exchange": "NSE", "scrip_code": "500570", "name": "Tata Motors Ltd", "sector": "Automotive"},
    {"symbol": "SBIN", "exchange": "NSE", "scrip_code": "500112", "name": "State Bank of India", "sector": "Banking"},
    {"symbol": "ITC", "exchange": "NSE", "scrip_code": "500875", "name": "ITC Ltd", "sector": "FMCG"},
    {"symbol": "BHARTIARTL", "exchange": "NSE", "scrip_code": "532454", "name": "Bharti Airtel Ltd", "sector": "Telecom"},
    {"symbol": "LT", "exchange": "NSE", "scrip_code": "500510", "name": "Larsen & Toubro Ltd", "sector": "Infrastructure"},
    {"symbol": "AXISBANK", "exchange": "NSE", "scrip_code": "532215", "name": "Axis Bank Ltd", "sector": "Banking"},
    {"symbol": "KOTAKBANK", "exchange": "NSE", "scrip_code": "500247", "name": "Kotak Mahindra Bank Ltd", "sector": "Banking"},
    {"symbol": "HINDUNILVR", "exchange": "NSE", "scrip_code": "500696", "name": "Hindustan Unilever Ltd", "sector": "FMCG"},
    {"symbol": "MARUTI", "exchange": "NSE", "scrip_code": "532500", "name": "Maruti Suzuki India Ltd", "sector": "Automotive"},
    {"symbol": "SUNPHARMA", "exchange": "NSE", "scrip_code": "524715", "name": "Sun Pharmaceutical Industries Ltd", "sector": "Pharma"},
    {"symbol": "BAJFINANCE", "exchange": "NSE", "scrip_code": "500034", "name": "Bajaj Finance Ltd", "sector": "Financial Services"},
    {"symbol": "TATASTEEL", "exchange": "NSE", "scrip_code": "500470", "name": "Tata Steel Ltd", "sector": "Metals"},
    {"symbol": "ASIANPAINT", "exchange": "NSE", "scrip_code": "500820", "name": "Asian Paints Ltd", "sector": "Paints & Coatings"},
    {"symbol": "TITAN", "exchange": "NSE", "scrip_code": "500114", "name": "Titan Company Ltd", "sector": "Consumer Discretionary"},
    {"symbol": "WIPRO", "exchange": "NSE", "scrip_code": "507685", "name": "Wipro Ltd", "sector": "IT Services"},
    {"symbol": "SENSEX", "exchange": "BSE", "scrip_code": "1", "name": "S&P BSE Sensex Index", "sector": "Index"},
    {"symbol": "NIFTY 50", "exchange": "NSE", "scrip_code": "26000", "name": "NIFTY 50 Benchmark Index", "sector": "Index"},
    {"symbol": "BANKNIFTY", "exchange": "NSE", "scrip_code": "26009", "name": "NIFTY Bank Sectoral Index", "sector": "Index"}
]

# Liquid NSE 200+ fallback universe (used when NSE_LIST_URL is rate-limited/offline)
NSE_200_FALLBACK_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "BHARTIARTL", "SBIN", "INFY", "LICI", "ITC", "HINDUNILVR",
    "LT", "BAJFINANCE", "HCLTECH", "MARUTI", "SUNPHARMA", "ADANIENT", "KOTAKBANK", "TITAN", "ONGC", "TATAMOTORS",
    "NTPC", "AXISBANK", "ADANIPORTS", "ULTRACEMCO", "POWERGRID", "BAJAJFINSV", "COALINDIA", "WIPRO", "JSWSTEEL", "M&M",
    "ASIANPAINT", "BEL", "HAL", "SIEMENS", "TRENT", "INDIGO", "DLF", "DMART", "GRASIM", "HINDALCO",
    "NESTLEIND", "TATASTEEL", "TECHM", "VEDL", "DIVISLAB", "DRREDDY", "CIPLA", "APOLLOHOSP", "EICHERMOT", "HEROMOTOCO",
    "BAJAJ-AUTO", "TATACONSUM", "TATAPOWER", "BPCL", "IOC", "GAIL", "PFC", "RECLTD", "IRFC", "VBL",
    "ZOMATO", "JIOFIN", "PIDILITIND", "HAVELLS", "CHOLAFIN", "SHRIRAMFIN", "SBILIFE", "HDFCLIFE", "ICICIPRULI", "ICICIGI",
    "INDUSINDBK", "BANKBARODA", "PNB", "CANBK", "UNIONBANK", "INDIANB", "FEDERALBNK", "IDFCFIRSTB", "AUBANK", "BANDHANBNK",
    "GODREJCP", "DABUR", "MARICO", "COLPAL", "BRITANNIA", "UBL", "UNITDSPR", "PGHH", "EMAMILTD", "TATACHEM",
    "AMBUJACEM", "SHREECEM", "ACC", "DALBHARAT", "JKCEMENT", "RAMCOCEM", "POLYCAB", "KEI", "CGPOWER", "ABB",
    "BHEL", "CUMMINSIND", "THERMAX", "ASTRAL", "SUPREMEIND", "TIINDIA", "ASHOKLEY", "TVSMOTOR", "BHARATFORG", "MOTHERSON",
    "BOSCHLTD", "MRF", "BALKRISIND", "EXIDEIND", "SONACOMS", "ESCORTS", "TORNTPHARM", "LUPIN", "AUROPHARMA", "BIOCON",
    "ALKEM", "GLAND", "LAURUSLABS", "ZYDUSLIFE", "MANKIND", "MAXHEALTH", "FORTIS", "LALPATHLAB", "SYNGENE", "IPCALAB",
    "LTIM", "PERSISTENT", "COFORGE", "MPHASIS", "LTTS", "TATAELXSI", "KPITTECH", "OFSS", "NAUKRI", "DIXON",
    "VOLTAS", "BLUESTARCO", "CROMPTON", "WHIRLPOOL", "PAGEIND", "ABFRL", "KALYANKJIL", "BATAINDIA", "RELAXO", "JUBLFOOD",
    "DEVYANI", "WESTLIFE", "IRCTC", "CONCOR", "GMRINFRA", "INDUSTOWER", "IDEA", "TATACOMM", "HFCL", "SAIL",
    "JINDALSTEL", "NMDC", "HINDZINC", "NATIONALUM", "APLAPOLLO", "JSL", "OIL", "IGL", "MGL", "GUJGASLTD",
    "ATGL", "PETRONET", "ADANIGREEN", "ADANIPOWER", "ADANIENSOL", "NHPC", "SJVN", "TORNTPOWER", "JSWENERGY", "CESC",
    "SUZLON", "INOXWIND", "SOLARINDS", "BDL", "MAZDOCK", "COCHINSHIP", "GRSE", "HUDCO", "NBCC", "RVNL",
    "IRCON", "RAILTEL", "PIIND", "UPL", "SRF", "NAVINFLUOR", "DEEPAKNTR", "ATUL", "CLEAN", "AARTIIND",
    "FLUOROCHEM", "MUTHOOTFIN", "MANAPPURAM", "LICHSGFIN", "BAJAJHLDNG", "SBICARD", "HDFCAMC", "NAM-INDIA", "ANGELONE", "CDSL",
    "MCX", "BSE", "CAMS", "KFINTECH", "NYKAA", "PAYTM", "POLICYBZR", "DELHIVERY", "PRESTIGE", "OBEROIRLTY",
    "GODREJPROP", "LODHA", "PHOENIXLTD", "BRIGADE", "SOBHA",
]


def fetch_all_nse_listed_symbols() -> List[Dict[str, Any]]:
    """Downloads official master list of active equities from NSE India."""
    logging.info(f"Downloading NSE securities master from {NSE_LIST_URL}...")
    try:
        res = requests.get(NSE_LIST_URL, headers=HTTP_HEADERS, timeout=15)
        if res.status_code == 200:
            df = pd.read_csv(io.StringIO(res.text))
            df = df[df["SERIES"] == "EQ"].copy()
            stocks = []
            for _, row in df.iterrows():
                sym = str(row.get("SYMBOL", "")).strip()
                if sym:
                    stocks.append({
                        "symbol": sym,
                        "exchange": "NSE",
                        "name": str(row.get("NAME OF COMPANY", sym)).strip(),
                        "isin": str(row.get("ISIN NUMBER", "")).strip(),
                        "sector": "Equities"
                    })
            logging.info(f"Fetched {len(stocks)} active NSE equities.")
            return stocks
    except Exception as e:
        logging.warning(f"Could not download live NSE list ({e}). Using core list.")
    return CORE_NSE_BSE_UNIVERSE


def download_single_ticker_ohlcv(
    symbol: str,
    exchange: str = "NSE",
    period: str = "12y",
    start_date: Optional[str] = "2014-01-01",
    refresh: bool = False,
) -> Optional[pd.DataFrame]:
    """Downloads corporate-action-adjusted daily OHLCV data using Yahoo Finance into {SYM}-EQ.csv."""
    clean_sym = symbol.strip().upper()
    if clean_sym in ["NIFTY 50", "^NSEI"]:
        yf_ticker = "^NSEI"
        out_name = "NIFTY_50.csv"
    elif clean_sym in ["BANKNIFTY", "^NSEBANK"]:
        yf_ticker = "^NSEBANK"
        out_name = "BANKNIFTY.csv"
    elif clean_sym in ["SENSEX", "^BSESN"]:
        yf_ticker = "^BSESN"
        out_name = "SENSEX.csv"
    elif exchange == "BSE":
        yf_ticker = f"{clean_sym}.BO"
        out_name = f"{clean_sym}-EQ.csv"
    else:
        yf_ticker = f"{clean_sym}.NS"
        out_name = f"{clean_sym}-EQ.csv"

    csv_path = os.path.join(DATA_CACHE_DIR, out_name)
    if not refresh and os.path.exists(csv_path):
        try:
            existing = pd.read_csv(csv_path)
            if len(existing) >= 2200 and "Date" in existing.columns and "Close" in existing.columns:
                return existing
        except Exception:
            pass

    try:
        if start_date:
            df = yf.download(yf_ticker, start=start_date, interval="1d", progress=False, auto_adjust=True)
        else:
            df = yf.download(yf_ticker, period=period, interval="1d", progress=False, auto_adjust=True)
        if df is not None and not df.empty:
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df.reset_index()
            date_col = "Date" if "Date" in df.columns else df.columns[0]
            out_df = pd.DataFrame({
                "Date": pd.to_datetime(df[date_col]).dt.strftime("%Y-%m-%d"),
                "Open": pd.to_numeric(df["Open"], errors="coerce"),
                "High": pd.to_numeric(df["High"], errors="coerce"),
                "Low": pd.to_numeric(df["Low"], errors="coerce"),
                "Close": pd.to_numeric(df["Close"], errors="coerce"),
                "Volume": pd.to_numeric(df.get("Volume", 0), errors="coerce").fillna(0).astype("int64"),
            }).dropna(subset=["Date", "Close"]).drop_duplicates(subset=["Date"], keep="last").sort_values("Date")
            if len(out_df) >= 300:
                out_df.to_csv(csv_path, index=False)
                out_df["symbol"] = clean_sym
                out_df["exchange"] = exchange
                return out_df
    except Exception as e:
        logging.warning(f"Error fetching {clean_sym} ({yf_ticker}): {e}")
    return None


def batch_ingest_historical_data(
    universe: List[Dict[str, Any]],
    max_workers: int = 8,
    period: str = "12y",
    start_date: Optional[str] = "2014-01-01",
    refresh: bool = False,
) -> Dict[str, pd.DataFrame]:
    """Ingests historical data in parallel across all specified stocks."""
    logging.info(f"Starting batch historical download for {len(universe)} symbols with {max_workers} threads...")
    results = {}

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(
                download_single_ticker_ohlcv,
                item["symbol"],
                item.get("exchange", "NSE"),
                period,
                start_date,
                refresh,
            ): item
            for item in universe
        }
        
        completed = 0
        for future in as_completed(future_map):
            item = future_map[future]
            sym = item["symbol"]
            completed += 1
            try:
                df = future.result()
                if df is not None and not df.empty:
                    results[sym] = df
            except Exception as e:
                logging.warning(f"Failed processing {sym}: {e}")
                
            if completed % 10 == 0 or completed == len(universe):
                logging.info(f"Progress: {completed}/{len(universe)} stocks processed ({len(results)} successful)")

    return results


async def persist_to_postgres(historical_map: Dict[str, pd.DataFrame], universe: List[Dict[str, Any]]) -> None:
    """Inserts / updates the master securities catalogue and historical stock candles in PostgreSQL."""
    try:
        conn = await asyncpg.connect(
            host=PG_HOST,
            port=PG_PORT,
            user=PG_USER,
            password=PG_PASSWORD,
            database=PG_DATABASE
        )
    except Exception as e:
        logging.warning(f"PostgreSQL connection unavailable ({e}). Data saved in local cache {DATA_CACHE_DIR}.")
        return

    try:
        # 1. Upsert Securities Master
        sec_records = []
        for item in universe:
            sec_records.append((
                item["symbol"],
                item.get("exchange", "NSE"),
                item.get("scrip_code"),
                item.get("isin"),
                item.get("name", item["symbol"]),
                item.get("sector", "Equities"),
                True,
                0.0
            ))
        
        if sec_records:
            await conn.executemany(
                """
                INSERT INTO securities_master (symbol, exchange, scrip_code, isin, company_name, sector, is_active, market_cap_cr)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                ON CONFLICT (symbol, exchange) DO UPDATE
                SET company_name = EXCLUDED.company_name,
                    isin = EXCLUDED.isin,
                    sector = EXCLUDED.sector,
                    scrip_code = EXCLUDED.scrip_code
                """,
                sec_records
            )
            logging.info(f"Upserted {len(sec_records)} records into securities_master table.")

        # 2. Bulk Insert Historical Candles
        candle_records = []
        for sym, df in historical_map.items():
            ex = df["exchange"].iloc[0] if "exchange" in df.columns else "NSE"
            for _, row in df.iterrows():
                try:
                    dt = row["Date"].date() if hasattr(row["Date"], "date") else pd.to_datetime(row["Date"]).date()
                    close_p = float(row["Close"] if "Close" in row else row["Adj Close"])
                    open_p = float(row["Open"]) if "Open" in row else close_p
                    high_p = float(row["High"]) if "High" in row else close_p
                    low_p = float(row["Low"]) if "Low" in row else close_p
                    vol = int(row["Volume"]) if "Volume" in row else 100000
                    pct = round(((close_p - open_p) / open_p) * 100, 2) if open_p > 0 else 0.0
                    candle_records.append((sym, ex, dt, open_p, high_p, low_p, close_p, vol, pct))
                except Exception:
                    continue

        if candle_records:
            await conn.executemany(
                """
                INSERT INTO historical_stock_data (symbol, exchange, date, open_price, high_price, low_price, close_price, volume, pct_change)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                ON CONFLICT (symbol, exchange, date) DO UPDATE
                SET close_price = EXCLUDED.close_price, volume = EXCLUDED.volume, pct_change = EXCLUDED.pct_change
                """,
                candle_records
            )
            logging.info(f"Persisted {len(candle_records)} historical OHLCV rows into PostgreSQL.")

    finally:
        await conn.close()


def run_complete_ingestion(
    limit: Optional[int] = 220,
    start_date: Optional[str] = "2014-01-01",
    max_workers: int = 8,
    refresh: bool = False,
):
    """Main execution function to discover instruments, ingest 2014+ history, and persist."""
    fallback_items = [{"symbol": s, "exchange": "NSE", "name": s, "sector": "Equities"} for s in NSE_200_FALLBACK_SYMBOLS]
    nse_stocks = fetch_all_nse_listed_symbols()
    seen = set()
    universe: List[Dict[str, Any]] = []
    for item in CORE_NSE_BSE_UNIVERSE + fallback_items + nse_stocks:
        sym = str(item["symbol"]).strip().upper()
        if sym and sym not in seen:
            seen.add(sym)
            universe.append(item)

    if limit:
        universe = universe[:limit]

    logging.info(f"Total Target Universe: {len(universe)} symbols across NSE and BSE.")

    hist_data = batch_ingest_historical_data(
        universe, max_workers=max_workers, period="12y", start_date=start_date, refresh=refresh
    )
    asyncio.run(persist_to_postgres(hist_data, universe))
    logging.info(f"Complete NSE & BSE historical ingestion finished ({len(hist_data)} cached).")
    return len(hist_data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=220)
    parser.add_argument("--start", type=str, default="2014-01-01")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    run_complete_ingestion(limit=args.limit, start_date=args.start, max_workers=args.workers, refresh=args.refresh)
