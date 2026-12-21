"""Survivorship-free Point-in-Time (PIT) NSE universe builder & delisting handler."""

from __future__ import annotations

import glob
import json
import os
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BHAVCOPY_DIR = os.path.join(REPO_ROOT, "NSE-Data-bank-main", "data")
DATA_CACHE_DIR = os.path.join(os.path.dirname(__file__), "data_cache")
SECTOR_MAP_PATH = os.path.join(DATA_CACHE_DIR, "sector_map.json")
PIT_MEMBERSHIP_PATH = os.path.join(DATA_CACHE_DIR, "pit_universe_membership.json")


def _load_json_dict(path: str) -> Dict[str, Any]:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_bhavcopy_file(csv_path: str) -> pd.DataFrame:
    """Parse an NSE sec_bhavdata_full CSV file into normalized equity bars."""
    df = pd.read_csv(csv_path)
    df.columns = [str(c).strip().upper() for c in df.columns]
    if "SYMBOL" not in df.columns or "DATE1" not in df.columns:
        return pd.DataFrame()

    df["SYMBOL"] = df["SYMBOL"].astype(str).str.strip().str.upper()
    if "SERIES" in df.columns:
        df["SERIES"] = df["SERIES"].astype(str).str.strip().str.upper()
        df = df[df["SERIES"].isin(["EQ", "BE"])]

    out = pd.DataFrame({
        "Symbol": df["SYMBOL"],
        "Date": pd.to_datetime(df["DATE1"].astype(str).str.strip(), errors="coerce").dt.strftime("%Y-%m-%d"),
        "Open": pd.to_numeric(df.get("OPEN_PRICE"), errors="coerce"),
        "High": pd.to_numeric(df.get("HIGH_PRICE"), errors="coerce"),
        "Low": pd.to_numeric(df.get("LOW_PRICE"), errors="coerce"),
        "Close": pd.to_numeric(df.get("CLOSE_PRICE"), errors="coerce"),
        "Volume": pd.to_numeric(df.get("TTL_TRD_QNTY"), errors="coerce").fillna(0.0),
        "TurnoverLacs": pd.to_numeric(df.get("TURNOVER_LACS"), errors="coerce").fillna(0.0),
        "ISIN": df["ISIN"].astype(str).str.strip() if "ISIN" in df.columns else df["SYMBOL"],
    })
    out = out.dropna(subset=["Symbol", "Date", "Close"])
    return out[out["Close"] > 0].reset_index(drop=True)


def inject_delisting_returns(
    df: pd.DataFrame,
    exit_reason: str = "ACTIVE",
    delist_recovery_px: Optional[float] = None,
) -> pd.DataFrame:
    """Append a terminal bar or adjust final return for delisted/suspended tickers."""
    if df is None or df.empty or exit_reason not in ("DELISTED", "SUSPENDED"):
        return df

    out = df.sort_values("Date").reset_index(drop=True).copy()
    last_close = float(out["Close"].iloc[-1])
    if last_close <= 0:
        return out

    term_px = (
        max(1e-4, float(delist_recovery_px))
        if delist_recovery_px is not None
        else max(1e-4, last_close * 0.05)  # 95% terminal haircut if zero recovery data
    )
    last_dt = pd.to_datetime(out["Date"].iloc[-1])
    next_dt = (last_dt + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    term_row = {
        "Symbol": out["Symbol"].iloc[-1] if "Symbol" in out.columns else "",
        "Date": next_dt,
        "Open": term_px,
        "High": term_px,
        "Low": term_px,
        "Close": term_px,
        "Volume": 0.0,
        "TerminalDelisting": True,
    }
    for col in out.columns:
        if col not in term_row:
            term_row[col] = out[col].iloc[-1]
    return pd.concat([out, pd.DataFrame([term_row])], ignore_index=True)


def build_pit_membership(
    bhavcopy_dir: str = BHAVCOPY_DIR,
    data_cache_dir: str = DATA_CACHE_DIR,
    sector_map_path: str = SECTOR_MAP_PATH,
    fno_symbols: Optional[set[str]] = None,
    out_path: str = PIT_MEMBERSHIP_PATH,
) -> Dict[str, Dict[str, Any]]:
    """Build PIT universe membership spans from Bhavcopy archives and cached CSVs."""
    spans: Dict[str, Dict[str, Any]] = {}
    sectors = _load_json_dict(sector_map_path)
    fno_set = fno_symbols or set()
    global_max_date = ""

    # 1. Scan Bhavcopy files (stride-sampled when >250 daily files for fast PIT span discovery)
    bhav_files = sorted(glob.glob(os.path.join(bhavcopy_dir, "sec_bhavdata_full_*.csv")))
    if len(bhav_files) > 250:
        stride = max(1, len(bhav_files) // 200)
        sampled = bhav_files[::stride]
        if bhav_files[-1] not in sampled:
            sampled.append(bhav_files[-1])
        bhav_files = sampled

    for path in bhav_files:
        parsed = parse_bhavcopy_file(path)
        if parsed.empty:
            continue
        file_max = str(parsed["Date"].max())
        if file_max > global_max_date:
            global_max_date = file_max
        for sym, grp in parsed.groupby("Symbol"):
            s_clean = str(sym).upper()
            d_min = str(grp["Date"].min())
            d_max = str(grp["Date"].max())
            isin = str(grp["ISIN"].iloc[-1]) if "ISIN" in grp.columns else s_clean
            rec = spans.get(s_clean)
            if rec is None:
                spans[s_clean] = {
                    "isin": isin,
                    "symbol": s_clean,
                    "start_date": d_min,
                    "end_date": d_max,
                    "sector": str(sectors.get(s_clean, "OTHER")),
                    "is_fno": s_clean in fno_set,
                }
            else:
                rec["start_date"] = min(rec["start_date"], d_min)
                rec["end_date"] = max(rec["end_date"], d_max)

    # 2. Merge cached equity CSVs
    for path in sorted(glob.glob(os.path.join(data_cache_dir, "*-EQ.csv"))):
        sym = os.path.basename(path).replace("-EQ.csv", "").upper()
        try:
            df = pd.read_csv(path, usecols=["Date", "Close"])
            dts = pd.to_datetime(df["Date"], errors="coerce").dropna().dt.strftime("%Y-%m-%d")
            if dts.empty:
                continue
            d_min = str(dts.min())
            d_max = str(dts.max())
            if d_max > global_max_date:
                global_max_date = d_max
            rec = spans.get(sym)
            if rec is None:
                spans[sym] = {
                    "isin": sym,
                    "symbol": sym,
                    "start_date": d_min,
                    "end_date": d_max,
                    "sector": str(sectors.get(sym, "OTHER")),
                    "is_fno": sym in fno_set,
                }
            else:
                rec["start_date"] = min(rec["start_date"], d_min)
                rec["end_date"] = max(rec["end_date"], d_max)
        except (OSError, ValueError, KeyError):
            continue

    # 3. Classify active vs delisted relative to latest observed market date
    cutoff = (
        (pd.to_datetime(global_max_date) - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
        if global_max_date
        else ""
    )
    for rec in spans.values():
        rec["exit_reason"] = "DELISTED" if (cutoff and rec["end_date"] < cutoff) else "ACTIVE"

    if out_path:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump({"global_max_date": global_max_date, "symbols": spans}, fh, indent=2)
    return spans


def filter_pit_panel(
    panel_df: pd.DataFrame,
    membership: Dict[str, Dict[str, Any]],
    as_of_date: str,
    min_adv_inr: float = 5e7,
) -> pd.DataFrame:
    """Strictly filter a cross-sectional snapshot on as_of_date using PIT membership and ADV."""
    if panel_df is None or panel_df.empty:
        return panel_df
    keep_mask = np.zeros(len(panel_df), dtype=bool)
    syms = panel_df["Symbol"].astype(str).str.upper().to_numpy()
    adv_vals = (
        pd.to_numeric(panel_df["ADV_INR"], errors="coerce").fillna(np.inf).to_numpy()
        if "ADV_INR" in panel_df.columns
        else np.full(len(panel_df), np.inf)
    )
    for idx, (sym, adv) in enumerate(zip(syms, adv_vals)):
        meta = membership.get(sym)
        if not meta:
            continue
        if str(meta["start_date"]) <= as_of_date <= str(meta["end_date"]) and adv >= min_adv_inr:
            keep_mask[idx] = True
    return panel_df.loc[keep_mask].reset_index(drop=True)
