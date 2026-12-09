"""
QuantCopilot AI - High Performance Bhavcopy Bank Ingestion & GNN Matrix Generator
Extracts 15-year historical time series from NSE-Data-bank-main (full + historic_data)
into ml_service/data_cache, backfills Trades from historic_data, runs corporate-action
adjustment, and generates clean GNN adjacency matrices.
"""

import glob
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Set

import numpy as np
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

BHAVCOPY_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "NSE-Data-bank-main", "data"))
HISTORIC_BHAV_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "NSE-Data-bank-main", "historic_data"))
DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))
os.makedirs(DATA_CACHE_DIR, exist_ok=True)

TARGET_SYMBOLS: Set[str] = {
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "TATAMOTORS",
    "SBIN", "ITC", "BHARTIARTL", "LT", "AXISBANK", "KOTAKBANK",
    "HINDUNILVR", "MARUTI", "SUNPHARMA", "BAJFINANCE", "TATASTEEL",
    "ASIANPAINT", "TITAN", "WIPRO",
    # Expanded NIFTY 50 / Next 50 liquid equities
    "HCLTECH", "BAJAJFINSV", "NTPC", "ONGC", "POWERGRID", "COALINDIA",
    "ADANIENT", "ADANIPORTS", "M&M", "NESTLEIND", "ULTRACEMCO", "JSWSTEEL",
    "GRASIM", "TECHM", "INDUSINDBK", "CIPLA", "DRREDDY", "APOLLOHOSP",
    "DIVISLAB", "BRITANNIA", "EICHERMOT", "TATACONSUM", "SBILIFE", "HDFCLIFE",
    "BPCL", "HEROMOTOCO", "HINDALCO", "SHREECEM", "BAJAJ-AUTO", "TRENT",
    "VEDL", "DLF", "TATAPOWER", "INDIGO", "SIEMENS", "DMART", "BANKBARODA",
    "PNB", "CANBK", "BEL", "HAL", "IRCTC", "POLYCAB", "PIDILITIND",
}

INDIAN_SECURITY_META = {
    "RELIANCE": {"name": "Reliance Industries Ltd", "sector": "Energy"},
    "TCS": {"name": "Tata Consultancy Services", "sector": "IT Services"},
    "HDFCBANK": {"name": "HDFC Bank Ltd", "sector": "Banking"},
    "INFY": {"name": "Infosys Ltd", "sector": "IT Services"},
    "ICICIBANK": {"name": "ICICI Bank Ltd", "sector": "Banking"},
    "TATAMOTORS": {"name": "Tata Motors Ltd", "sector": "Automotive"},
    "SBIN": {"name": "State Bank of India", "sector": "Banking"},
    "ITC": {"name": "ITC Ltd", "sector": "FMCG"},
    "BHARTIARTL": {"name": "Bharti Airtel Ltd", "sector": "Telecom"},
    "LT": {"name": "Larsen & Toubro Ltd", "sector": "Infrastructure"},
    "AXISBANK": {"name": "Axis Bank Ltd", "sector": "Banking"},
    "KOTAKBANK": {"name": "Kotak Mahindra Bank", "sector": "Banking"},
    "HINDUNILVR": {"name": "Hindustan Unilever Ltd", "sector": "FMCG"},
    "MARUTI": {"name": "Maruti Suzuki India", "sector": "Automotive"},
    "SUNPHARMA": {"name": "Sun Pharma Industries", "sector": "Pharma"},
    "BAJFINANCE": {"name": "Bajaj Finance Ltd", "sector": "Financial Services"},
    "TATASTEEL": {"name": "Tata Steel Ltd", "sector": "Metals"},
    "ASIANPAINT": {"name": "Asian Paints Ltd", "sector": "Paints & Coatings"},
    "TITAN": {"name": "Titan Company Ltd", "sector": "Consumer Discretionary"},
    "WIPRO": {"name": "Wipro Ltd", "sector": "IT Services"},
}


def parse_single_bhavcopy(file_path: str) -> List[Dict[str, Any]]:
    """Reads a single full bhavcopy CSV and extracts rows for TARGET_SYMBOLS in EQ/BE series."""
    records = []
    try:
        df = pd.read_csv(file_path, skipinitialspace=True, on_bad_lines="skip")
        df.columns = [c.strip().upper() for c in df.columns]

        if "SYMBOL" not in df.columns or "SERIES" not in df.columns:
            return records

        df["SYMBOL"] = df["SYMBOL"].astype(str).str.strip().str.upper()
        df["SERIES"] = df["SERIES"].astype(str).str.strip().str.upper()
        df = df[(df["SERIES"].isin(["EQ", "BE"])) & (df["SYMBOL"].isin(TARGET_SYMBOLS))]

        for row in df.itertuples(index=False):
            sym = str(getattr(row, "SYMBOL", "")).strip()
            date_raw = str(getattr(row, "DATE1", "")).strip()

            try:
                date_val = pd.to_datetime(date_raw, format="%d-%b-%Y").strftime("%Y-%m-%d")
            except Exception:
                try:
                    date_val = pd.to_datetime(date_raw).strftime("%Y-%m-%d")
                except Exception:
                    continue

            try:
                open_p = float(getattr(row, "OPEN_PRICE", 0.0))
                high_p = float(getattr(row, "HIGH_PRICE", 0.0))
                low_p = float(getattr(row, "LOW_PRICE", 0.0))
                close_p = float(getattr(row, "CLOSE_PRICE", 0.0))
                avg_p = float(getattr(row, "AVG_PRICE", close_p))
                vol = int(float(getattr(row, "TTL_TRD_QNTY", 0)))
                trades_raw = getattr(row, "NO_OF_TRADES", 0)
                trades = int(float(trades_raw)) if str(trades_raw).strip() not in {"-", "", "nan", "None"} else 0

                deliv_qty_raw = str(getattr(row, "DELIV_QTY", "-")).strip()
                deliv_qty = int(float(deliv_qty_raw)) if deliv_qty_raw not in {"-", "", "nan", "None"} else 0

                deliv_per_raw = str(getattr(row, "DELIV_PER", "-")).strip()
                deliv_pct = float(deliv_per_raw) if deliv_per_raw not in {"-", "", "nan", "None"} else 0.0

                if close_p > 0 and vol > 0:
                    records.append({
                        "Symbol": sym,
                        "Date": date_val,
                        "Open": open_p,
                        "High": high_p,
                        "Low": low_p,
                        "Close": close_p,
                        "AvgPrice": avg_p,
                        "Volume": vol,
                        "Trades": trades,
                        "DelivQty": deliv_qty,
                        "DelivPct": deliv_pct,
                    })
            except Exception:
                continue
    except Exception:
        pass

    return records


def parse_historic_trades_bhavcopy(file_path: str) -> List[Dict[str, Any]]:
    """Extracts TOTALTRADES from NSE-Data-bank-main/historic_data/cm*bhav.csv to backfill 2011-2021 trades."""
    records = []
    try:
        df = pd.read_csv(file_path, skipinitialspace=True, on_bad_lines="skip")
        df.columns = [c.strip().upper() for c in df.columns]
        if "SYMBOL" not in df.columns or "SERIES" not in df.columns or "TOTALTRADES" not in df.columns:
            return records

        df["SYMBOL"] = df["SYMBOL"].astype(str).str.strip().str.upper()
        df["SERIES"] = df["SERIES"].astype(str).str.strip().str.upper()
        df = df[(df["SERIES"].isin(["EQ", "BE"])) & (df["SYMBOL"].isin(TARGET_SYMBOLS))]

        for row in df.itertuples(index=False):
            sym = str(getattr(row, "SYMBOL", "")).strip()
            ts_raw = str(getattr(row, "TIMESTAMP", "")).strip()
            try:
                date_val = pd.to_datetime(ts_raw, format="%d-%b-%Y").strftime("%Y-%m-%d")
            except Exception:
                try:
                    date_val = pd.to_datetime(ts_raw).strftime("%Y-%m-%d")
                except Exception:
                    continue
            try:
                tr = int(float(getattr(row, "TOTALTRADES", 0)))
                if tr > 0:
                    records.append({"Symbol": sym, "Date": date_val, "Trades": tr})
            except Exception:
                continue
    except Exception:
        pass
    return records


def ingest_bhavcopy_bank(max_workers: int = 8, symbols_filter: Optional[Set[str]] = None):
    """Parses all full + historic bhavcopies in parallel, backfills Trades, adjusts corporate actions, and saves CSVs."""
    active_syms = symbols_filter or TARGET_SYMBOLS
    all_files = sorted(glob.glob(os.path.join(BHAVCOPY_DIR, "*.csv")))
    if not all_files:
        logging.error(f"No bhavcopy CSV files found in {BHAVCOPY_DIR}!")
        return

    logging.info(f"Starting parallel ingestion of {len(all_files)} NSE full Bhavcopy files...")
    start_time = time.time()

    extracted_data: Dict[str, List[Dict[str, Any]]] = {sym: [] for sym in active_syms}

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(parse_single_bhavcopy, fp): fp for fp in all_files}
        processed = 0
        for future in as_completed(futures):
            for rec in future.result():
                sym = rec["Symbol"]
                if sym in extracted_data:
                    extracted_data[sym].append(rec)
            processed += 1
            if processed % 1000 == 0 or processed == len(all_files):
                logging.info(f"Processed [{processed:04d}/{len(all_files):04d}] full Bhavcopies")

    # Backfill Trades count from historic_data (2011-2021) where full bhavcopy had 0
    hist_trades_map: Dict[str, Dict[str, int]] = {sym: {} for sym in active_syms}
    hist_files = sorted(glob.glob(os.path.join(HISTORIC_BHAV_DIR, "*.csv")))
    if hist_files:
        logging.info(f"Backfilling TOTALTRADES from {len(hist_files)} historic_data Bhavcopy files...")
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            h_futures = {executor.submit(parse_historic_trades_bhavcopy, fp): fp for fp in hist_files}
            for future in as_completed(h_futures):
                for rec in future.result():
                    sym = rec["Symbol"]
                    if sym in hist_trades_map:
                        hist_trades_map[sym][rec["Date"]] = rec["Trades"]

    elapsed = time.time() - start_time
    logging.info(f"Bhavcopy parsing complete in {elapsed:.2f}s. Saving series...")

    from ml_service.corporate_action_adjuster import adjust_dataframe_corporate_actions

    symbol_dfs: Dict[str, pd.DataFrame] = {}
    for sym, rows in extracted_data.items():
        if not rows:
            continue

        df = pd.DataFrame(rows)
        df.drop_duplicates(subset=["Date"], keep="last", inplace=True)
        df.sort_values(by="Date", inplace=True)
        df.reset_index(drop=True, inplace=True)

        # Backfill missing Trades from historic_data map
        tr_lookup = hist_trades_map.get(sym, {})
        if tr_lookup:
            missing_tr = df["Trades"] <= 0
            df.loc[missing_tr, "Trades"] = df.loc[missing_tr, "Date"].map(tr_lookup).fillna(0).astype(int)

        # Adjust corporate actions before writing cache
        df = adjust_dataframe_corporate_actions(df, sym)

        csv_path = os.path.join(DATA_CACHE_DIR, f"{sym}-EQ.csv")
        df.to_csv(csv_path, index=False)
        symbol_dfs[sym] = df

    logging.info(f"Saved {len(symbol_dfs)} adjusted symbol CSVs to {DATA_CACHE_DIR}.")

    # Build clean GNN adjacency payload from adjusted returns (no bfill!)
    close_series = {sym: df.set_index("Date")["Close"] for sym, df in symbol_dfs.items() if "Close" in df.columns and len(df) > 250}
    if close_series:
        aligned_df = pd.DataFrame(close_series).sort_index().ffill(limit=2)
        log_returns = np.log(aligned_df / aligned_df.shift(1)).dropna(how="all")
        corr_matrix = log_returns.corr(min_periods=60).abs().to_numpy().copy()
        np.fill_diagonal(corr_matrix, 1.0)
        corr_matrix = np.nan_to_num(corr_matrix, nan=0.0)

        symbols = list(aligned_df.columns)
        adj_matrix = np.clip(corr_matrix, 0.0, 1.0)

        nodes = []
        for idx, sym in enumerate(symbols):
            centrality = float(np.mean(adj_matrix[idx]))
            volatility = float(np.std(adj_matrix[idx]))
            risk_score = float(np.clip(centrality * 0.45 + volatility * 0.55, 0.1, 0.95))
            contagion = float(np.clip(centrality * 0.82, 0.1, 0.99))

            meta = INDIAN_SECURITY_META.get(sym, {"name": sym, "sector": "Equities"})
            nodes.append({
                "node_id": str(idx),
                "asset_name": sym,
                "company_name": meta["name"],
                "sector": meta["sector"],
                "risk_score": round(risk_score, 2),
                "centrality": round(centrality, 2),
                "systemic_contagion_factor": round(contagion, 2),
                "features": [round(volatility, 4), round(centrality, 4), round(risk_score, 4), round(contagion, 4)],
            })

        gnn_payload = {
            "timestamp": pd.Timestamp.now().isoformat(),
            "overall_system_risk": round(float(np.mean([n["risk_score"] for n in nodes])), 2),
            "regime_classification": "ADJUSTED_15Y_BHAVCOPY_CORRELATION_REGIME",
            "nodes": nodes,
            "adjacency_matrix": adj_matrix.tolist(),
        }

        gnn_json_path = os.path.join(DATA_CACHE_DIR, "gnn_correlation_payload.json")
        with open(gnn_json_path, "w") as f:
            json.dump(gnn_payload, f, indent=2)
        logging.info(f"Updated clean GNN adjacency matrix for {len(nodes)} assets: {gnn_json_path}")


if __name__ == "__main__":
    ingest_bhavcopy_bank()
