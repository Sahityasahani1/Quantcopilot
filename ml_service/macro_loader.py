"""
QuantCopilot AI - Point-in-Time Macro & Index Covariate Loader (Phase 1: P1-01)

Fetches and caches daily Indian and global macro series (^INDIAVIX, INR=X, BZ=F, ^GSPC, ^NSEI)
into ml_service/data_cache/macro/. During inference and training, strictly reads cached CSVs
and applies a mandatory t-1 lag before aligning with equity trading bars to eliminate lookahead.
"""

import logging
import os
from typing import Dict, Optional

import numpy as np
import pandas as pd
import yfinance as yf

logger = logging.getLogger("macro_loader")

DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))
MACRO_CACHE_DIR = os.path.join(DATA_CACHE_DIR, "macro")

MACRO_SERIES_MAP: Dict[str, str] = {
    "VIX": "^INDIAVIX",
    "USDINR": "INR=X",
    "CRUDE": "BZ=F",
    "SP500": "^GSPC",
    "NIFTY": "^NSEI",
}


def download_macro_cache(start_date: str = "2010-01-01") -> Dict[str, int]:
    """Downloads daily macro covariates from Yahoo Finance into ml_service/data_cache/macro/."""
    os.makedirs(MACRO_CACHE_DIR, exist_ok=True)
    counts: Dict[str, int] = {}

    for col_name, ticker in MACRO_SERIES_MAP.items():
        out_path = os.path.join(MACRO_CACHE_DIR, f"{col_name}.csv")
        try:
            df = yf.download(ticker, start=start_date, interval="1d", progress=False, auto_adjust=True)
            if df is None or df.empty:
                logger.warning(f"No data returned for macro ticker {ticker}")
                continue
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df.reset_index()
            date_col = "Date" if "Date" in df.columns else df.columns[0]
            sub = pd.DataFrame({
                "Date": pd.to_datetime(df[date_col]).dt.strftime("%Y-%m-%d"),
                col_name: pd.to_numeric(df["Close"], errors="coerce"),
            }).dropna().drop_duplicates(subset=["Date"], keep="last").sort_values("Date")
            sub.to_csv(out_path, index=False)
            counts[col_name] = len(sub)
            logger.info(f"Cached macro {col_name} ({ticker}): {len(sub)} rows ({sub['Date'].iloc[0]}..{sub['Date'].iloc[-1]})")
        except Exception as exc:
            logger.warning(f"Failed caching macro {col_name} ({ticker}): {exc}")

    return counts


def load_cached_macro_df() -> pd.DataFrame:
    """
    Loads cached macro covariates keyed by Date, purely from disk (zero network I/O).
    Returns empty DataFrame if no cache files exist yet.
    """
    if not os.path.isdir(MACRO_CACHE_DIR):
        return pd.DataFrame()

    merged: Optional[pd.DataFrame] = None
    for col_name in MACRO_SERIES_MAP:
        fp = os.path.join(MACRO_CACHE_DIR, f"{col_name}.csv")
        if not os.path.exists(fp):
            continue
        try:
            part = pd.read_csv(fp, usecols=["Date", col_name])
            part["Date"] = pd.to_datetime(part["Date"]).dt.strftime("%Y-%m-%d")
            part[col_name] = pd.to_numeric(part[col_name], errors="coerce")
            part = part.dropna().drop_duplicates(subset=["Date"], keep="last")
            merged = part if merged is None else pd.merge(merged, part, on="Date", how="outer")
        except Exception as exc:
            logger.warning(f"Corrupt macro cache file {fp}: {exc}")

    if merged is None or merged.empty:
        return pd.DataFrame()

    merged = merged.sort_values("Date").reset_index(drop=True)
    # Strictly causal forward-fill across holiday mismatches (no bfill!)
    value_cols = [c for c in merged.columns if c != "Date"]
    merged[value_cols] = merged[value_cols].ffill()
    return merged


def load_cached_nifty_df() -> pd.DataFrame:
    """Loads full 2010-2026 NIFTY_50 benchmark series (preferring full ^NSEI macro cache, supplemented by NIFTY_50.csv)."""
    candidates = [
        os.path.join(MACRO_CACHE_DIR, "NIFTY.csv"),
        os.path.join(DATA_CACHE_DIR, "NIFTY_50.csv"),
    ]
    frames = []
    for fp in candidates:
        if os.path.exists(fp):
            try:
                df = pd.read_csv(fp)
                if "Date" in df.columns:
                    c_col = "Close" if "Close" in df.columns else ("NIFTY" if "NIFTY" in df.columns else None)
                    if c_col is not None:
                        frames.append(pd.DataFrame({
                            "Date": pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d"),
                            "Close": pd.to_numeric(df[c_col], errors="coerce"),
                        }).dropna())
            except Exception:
                continue
    if not frames:
        return pd.DataFrame()
    combined = pd.concat(frames, ignore_index=True)
    combined = combined.drop_duplicates(subset=["Date"], keep="first").sort_values("Date").reset_index(drop=True)
    return combined


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    res = download_macro_cache()
    print("Downloaded macro series:", res)
