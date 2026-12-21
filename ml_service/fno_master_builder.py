"""NSE F&O eligibility and lot-size master builder."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

import pandas as pd

DATA_CACHE_DIR = os.path.join(os.path.dirname(__file__), "data_cache")
FNO_MASTER_PATH = os.path.join(DATA_CACHE_DIR, "fno_master.json")

# Representative NSE F&O liquid constituents & baseline contract lot sizes.
# Updated dynamically when an NSE fo_mktlots.csv file is supplied.
DEFAULT_FNO_LOTS: Dict[str, int] = {
    "NIFTY_50": 75,
    "BANKNIFTY": 30,
    "FINNIFTY": 65,
    "RELIANCE": 250,
    "TCS": 175,
    "HDFCBANK": 550,
    "ICICIBANK": 700,
    "INFY": 400,
    "SBIN": 750,
    "BHARTIARTL": 475,
    "ITC": 1600,
    "LT": 150,
    "AXISBANK": 625,
    "KOTAKBANK": 400,
    "HINDUNILVR": 300,
    "BAJFINANCE": 125,
    "MARUTI": 50,
    "SUNPHARMA": 350,
    "TITAN": 175,
    "ASIANPAINT": 200,
    "ULTRACEMCO": 50,
    "NTPC": 1500,
    "POWERGRID": 1800,
    "ONGC": 2250,
    "TATAMOTORS": 550,
    "TATASTEEL": 5500,
    "JSWSTEEL": 675,
    "HINDALCO": 1400,
    "WIPRO": 3000,
    "HCLTECH": 350,
    "TECHM": 600,
    "COALINDIA": 1350,
    "ADANIENT": 300,
    "ADANIPORTS": 400,
    "BAJAJFINSV": 500,
    "M&M": 350,
    "DRREDDY": 625,
    "CIPLA": 650,
    "APOLLOHOSP": 125,
    "TRENT": 100,
    "BEL": 2850,
    "HAL": 150,
    "BHEL": 2625,
    "DLF": 825,
    "INDIGO": 150,
    "ZOMATO": 2000,
    "JIOFIN": 2350,
    "PFC": 1300,
    "RECLTD": 1000,
    "IRCTC": 875,
    "POLYCAB": 125,
    "DIXON": 50,
    "BSE": 375,
    "MCX": 200,
    "CDSL": 350,
    "ANGELONE": 250,
    "HDFCLIFE": 1100,
    "SBILIFE": 375,
    "ICICIGI": 325,
    "SHRIRAMFIN": 150,
    "CHOLAFIN": 625,
    "MUTHOOTFIN": 275,
    "FEDERALBNK": 5000,
    "IDFCFIRSTB": 7500,
    "INDUSINDBK": 500,
    "PNB": 8000,
    "BANKBARODA": 2925,
    "CANBK": 6750,
    "UNIONBANK": 4425,
    "TVSMOTOR": 350,
    "EICHERMOT": 175,
    "HEROMOTOCO": 150,
    "BAJAJ-AUTO": 75,
    "ASHOKLEY": 2500,
    "BHARATFORG": 500,
    "PERSISTENT": 100,
    "COFORGE": 150,
    "MPHASIS": 275,
    "KPITTECH": 400,
    "LTIM": 150,
    "OFSS": 75,
    "LUPIN": 425,
    "AUROPHARMA": 550,
    "DIVISLAB": 100,
    "BIOCON": 2500,
    "TORNTPHARM": 250,
    "ZYDUSLIFE": 900,
    "ALKEM": 125,
    "HAVELLS": 500,
    "VOLTAS": 375,
    "CUMMINSIND": 300,
    "ABB": 125,
    "SIEMENS": 150,
    "CGPOWER": 725,
    "SUZLON": 10000,
    "TATAPOWER": 1350,
    "NHPC": 6400,
    "GAIL": 4575,
    "IOC": 4875,
    "BPCL": 1800,
    "HINDPETRO": 2025,
    "PIDILITIND": 250,
    "DABUR": 1250,
    "MARICO": 1200,
    "GODREJCP": 500,
    "COLPAL": 225,
    "NESTLEIND": 200,
    "BRITANNIA": 100,
    "TATACONSUM": 550,
    "VBL": 1025,
    "UNITDSPR": 400,
    "UBL": 400,
    "JUBLFOOD": 1250,
    "TITAN": 175,
    "GRASIM": 250,
    "AMBUJACEM": 900,
    "ACC": 300,
    "SHREECEM": 25,
    "DALBHARAT": 275,
    "PIIND": 125,
    "SRF": 375,
    "UPL": 1355,
    "AARTIIND": 1000,
    "DEEPAKNTR": 300,
    "NMDC": 4500,
    "SAIL": 4000,
    "VEDL": 1150,
    "JINDALSTEL": 625,
    "NMDC": 4500,
    "MAZDOCK": 175,
    "COCHINSHIP": 250,
    "RVNL": 1375,
    "IRFC": 4250,
    "HUDCO": 2775,
    "NBCC": 6500,
    "SJVN": 5000,
}


def build_fno_master(
    mktlots_csv: Optional[str] = None,
    out_path: str = FNO_MASTER_PATH,
) -> Dict[str, Dict[str, Any]]:
    """Build symbol -> {is_fno, lot_size} JSON from NSE fo_mktlots.csv or defaults."""
    master: Dict[str, Dict[str, Any]] = {
        sym: {"is_fno": True, "lot_size": int(lot)}
        for sym, lot in sorted(DEFAULT_FNO_LOTS.items())
    }
    if mktlots_csv and os.path.isfile(mktlots_csv):
        df = pd.read_csv(mktlots_csv)
        df.columns = [str(c).strip().upper() for c in df.columns]
        sym_col = next((c for c in df.columns if "SYMBOL" in c), None)
        lot_cols = [c for c in df.columns if "LOT" in c or c.endswith("26") or c.endswith("25")]
        if sym_col and lot_cols:
            for _, row in df.iterrows():
                sym = str(row[sym_col]).strip().upper()
                if not sym or sym == "SYMBOL":
                    continue
                lot_val = pd.to_numeric(row[lot_cols[0]], errors="coerce")
                if pd.notna(lot_val) and float(lot_val) > 0:
                    master[sym] = {"is_fno": True, "lot_size": int(lot_val)}

    if out_path:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(master, fh, indent=2, sort_keys=True)
    return master


def load_fno_master(path: str = FNO_MASTER_PATH) -> Dict[str, Dict[str, Any]]:
    """Load cached F&O eligibility master, building defaults if absent."""
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data:
                return data
        except (OSError, ValueError):
            pass
    return build_fno_master(out_path=path)


def is_fno_eligible(symbol: str, master: Dict[str, Dict[str, Any]]) -> bool:
    rec = master.get(str(symbol).strip().upper())
    return bool(rec and rec.get("is_fno", False))


def get_lot_size(symbol: str, master: Dict[str, Dict[str, Any]]) -> int:
    rec = master.get(str(symbol).strip().upper())
    return max(1, int(rec.get("lot_size", 1))) if rec else 1
