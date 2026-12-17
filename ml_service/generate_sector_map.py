"""Generate/validate the symbol-to-sector map used by the XS promotion backtest.

The curated dictionary covers liquid NSE names. Unmapped symbols are explicitly
assigned OTHER. Pass --refresh-yfinance to enrich the map from Yahoo Finance's
company-sector metadata; the output remains deterministic for a fixed source.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from typing import Dict

ROOT = os.path.dirname(__file__)
DATA_DIR = os.path.join(ROOT, "data_cache")
DEFAULT_OUT = os.path.join(DATA_DIR, "sector_map.json")

# Stable, human-reviewed NSE sector buckets for large and commonly held names.
CURATED: Dict[str, str] = {}
_GROUPS = {
    "NIFTY_BANK": "HDFCBANK ICICIBANK SBIN AXISBANK KOTAKBANK INDUSINDBK BANKBARODA PNB FEDERALBNK IDFCFIRSTB",
    "NIFTY_IT": "TCS INFY WIPRO HCLTECH TECHM LTIM PERSISTENT COFORGE MPHASIS OFSS LTTS TATAELXSI",
    "NIFTY_PHARMA": "SUNPHARMA DRREDDY CIPLA DIVISLAB APOLLOHOSP TORNTPHARM ZYDUSLIFE LUPIN AUROPHARMA BIOCON MANKIND",
    "NIFTY_AUTO": "TATAMOTORS MARUTI M&M BAJAJ-AUTO HEROMOTOCO EICHERMOT TVSMOTOR ASHOKLEY BOSCH SONACOMS TIINDIA",
    "NIFTY_FMCG": "ITC HINDUNILVR NESTLEIND BRITANNIA TATACONSUM VBL DABUR GODREJCP MARICO UBL COLPAL",
    "NIFTY_ENERGY": "RELIANCE ONGC IOC BPCL HINDPETRO OIL GAIL PETRONET NTPC POWERGRID TATAPOWER ADANIGREEN ADANIPOWER",
    "NIFTY_METAL": "TATASTEEL JSWSTEEL HINDALCO VEDL NMDC SAIL JINDALSTEL NATIONALUM COALINDIA",
    "NIFTY_FINANCIAL_SERVICES": "BAJFINANCE BAJAJFINSV SHRIRAMFIN CHOLAFIN SBILIFE HDFCLIFE ICICIPRULI SBICARD PFC RECLTD",
    "NIFTY_REALTY": "DLF GODREJPROP PRESTIGE OBEROIRLTY PHOENIX SOBHA BRIGADE",
    "NIFTY_CHEMICALS": "PIDILITIND SRF PIIND TATACHEM UPL DEEPAKNTR AARTIIND NAVINFLUOR",
    "NIFTY_CEMENT": "ULTRACEMCO SHREECEM AMBUJACEM ACC DALBHARAT RAMCOCEM",
    "NIFTY_CAPITAL_GOODS": "LT SIEMENS ABB BEL BHEL HAL CUMMINSIND THERMAX VOLTAS",
    "NIFTY_TELECOM": "BHARTIARTL IDEA INDUSTOWER",
    "NIFTY_CONSUMER_DURABLES": "TITAN ASIANPAINT HAVELLS VOLTAS POLYCAB DIXON WHIRLPOOL",
}
for _sector, _symbols in _GROUPS.items():
    for _symbol in _symbols.split():
        CURATED[_symbol] = _sector


def build_map(data_dir: str, refresh_yfinance: bool = False, workers: int = 4) -> Dict[str, str]:
    symbols = sorted({name[:-7] for name in os.listdir(data_dir)
                      if name.endswith("-EQ.csv")})
    sectors = {symbol: CURATED.get(symbol, "OTHER") for symbol in symbols}
    if refresh_yfinance:
        try:
            import yfinance as yf
        except ImportError as exc:
            raise RuntimeError("Install yfinance to use --refresh-yfinance") from exc
        unmapped = [symbol for symbol in symbols if sectors[symbol] == "OTHER"]

        def _fetch_sector(symbol: str) -> tuple[str, str]:
            try:
                raw_sector = yf.Ticker(f"{symbol}.NS").info.get("sector")
                if raw_sector:
                    return symbol, str(raw_sector).strip().upper().replace(" ", "_")
            except Exception:
                pass
            return symbol, "OTHER"

        # Fetch concurrently so a 644-name refresh completes in minutes. Results
        # are written in sorted symbol order below, independent of completion order.
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            sectors.update(dict(pool.map(_fetch_sector, unmapped)))
    return sectors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=DATA_DIR)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--refresh-yfinance", action="store_true")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent yfinance lookups")
    parser.add_argument("--check", action="store_true", help="fail if the saved map does not cover current -EQ files")
    args = parser.parse_args()
    current = build_map(args.data_dir, args.refresh_yfinance, args.workers)
    if args.check:
        if not os.path.isfile(args.out):
            raise SystemExit(f"sector map missing: {args.out}")
        with open(args.out, encoding="utf-8") as handle:
            saved = json.load(handle)
        missing = sorted(set(current) - set(saved))
        if missing:
            raise SystemExit(f"sector map missing {len(missing)} symbols: {', '.join(missing[:20])}")
        print(f"sector map covers {len(current)} of {len(current)} symbols")
        return
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(current, handle, indent=2, sort_keys=True)
        handle.write("\n")
    mapped = sum(value != "OTHER" for value in current.values())
    print(f"wrote {len(current)} symbols ({mapped} mapped, {len(current) - mapped} OTHER) to {args.out}")


if __name__ == "__main__":
    main()
