import os
import io
import csv
import re
import sys
import json
import time
import asyncio
import logging
from typing import List, Optional, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, BackgroundTasks
import redis.asyncio as aioredis
import yfinance as yf
import pandas as pd
import numpy as np
import requests

from app.config import settings
from app.database import get_redis_client, get_pg_pool
from app.services.nse_calendar import nse_calendar, IST_OFFSET
from app.services.yahoo_direct_db import yahoo_db_engine, resolve_yahoo_symbol
from app.schemas import (
    IndianMarketPayloadSchema, 
    IndianMarketTickerSchema,
    MarketStatusSchema,
    HistoricalSeriesPayloadSchema,
    HistoricalCandleSchema,
    NiftySectorSummarySchema,
    SecurityMasterSchema,
    SecuritySearchItemSchema,
    SecuritiesCatalogPayloadSchema,
    MasterSyncResponseSchema,
    DBSyncStatsSchema,
    DirectDBSyncResponseSchema,
    SyncSingleStockResponseSchema,
    NseOverviewSchema,
    NseOverviewFundamentalsSchema,
    NseFiiDiiSchema,
    NseSurveillanceResponseSchema,
    SurveillanceItemSchema,
    SurveillanceCountsSchema,
)

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

router: APIRouter = APIRouter(prefix="/nse", tags=["Indian Market Feed"])

NSE_EQUITY_L_URL = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"
BSE_COMPANIES_URL = "https://www.bseindia.com/corporates/download/List_of_companies.csv"
DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "ml_service", "data_cache"))
os.makedirs(DATA_CACHE_DIR, exist_ok=True)

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

# Expanded Benchmark universe for NSE & BSE (All Major NIFTY 50, PSUs & Indices)
DEFAULT_INDIAN_TICKERS = [
    IndianMarketTickerSchema(token="26000", symbol="NIFTY 50", company_name="Nifty 50 Index", sector="Index", exchange="NSE", price=24350.50, prev_close=24052.25, open_price=24100.00, day_high=24410.00, day_low=24210.00, change_24h=1.24, change_pts=298.25, volume_24h=184500200, high_24h=24410.00, low_24h=24210.00, bid=24350.00, ask=24351.00, latency_ms=1.45, type="INDEX", pe_ratio=23.5, market_cap_cr=0, fifty_two_week_high=24900.0, fifty_two_week_low=21700.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="26009", symbol="BANKNIFTY", company_name="Bank Nifty Index", sector="Index", exchange="NSE", price=50820.25, prev_close=50376.90, open_price=50450.00, day_high=51100.00, day_low=50650.00, change_24h=0.88, change_pts=443.35, volume_24h=94200150, high_24h=51100.00, low_24h=50650.00, bid=50819.50, ask=50821.00, latency_ms=1.82, type="INDEX", pe_ratio=16.8, market_cap_cr=0, fifty_two_week_high=53200.0, fifty_two_week_low=44300.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="26037", symbol="FINNIFTY", company_name="Nifty Financial Services Index", sector="Index", exchange="NSE", price=23450.10, prev_close=23280.00, open_price=23300.00, day_high=23520.00, day_low=23250.00, change_24h=0.73, change_pts=170.10, volume_24h=45200000, high_24h=23520.00, low_24h=23250.00, bid=23449.00, ask=23451.00, latency_ms=1.60, type="INDEX", pe_ratio=17.5, market_cap_cr=0, fifty_two_week_high=24100.0, fifty_two_week_low=19800.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="1", symbol="SENSEX", company_name="S&P BSE Sensex Index", sector="Index", exchange="BSE", price=79850.15, prev_close=78981.35, open_price=79100.00, day_high=80120.00, day_low=79540.00, change_24h=1.10, change_pts=868.80, volume_24h=124500000, high_24h=80120.00, low_24h=79540.00, bid=79849.50, ask=79851.00, latency_ms=1.50, type="INDEX", pe_ratio=24.2, market_cap_cr=0, fifty_two_week_high=81500.0, fifty_two_week_low=71200.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="2885", symbol="RELIANCE", company_name="Reliance Industries Ltd", sector="Energy", exchange="NSE", price=2985.40, prev_close=2922.55, open_price=2930.00, day_high=3010.00, day_low=2940.00, change_24h=2.15, change_pts=62.85, volume_24h=14200450, high_24h=3010.00, low_24h=2940.00, bid=2985.00, ask=2985.50, latency_ms=1.12, type="EQUITY", pe_ratio=28.4, market_cap_cr=2018450.0, fifty_two_week_high=3217.9, fifty_two_week_low=2220.3, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="11536", symbol="TCS", company_name="Tata Consultancy Services", sector="IT Services", exchange="NSE", price=4210.80, prev_close=4229.85, open_price=4235.00, day_high=4260.00, day_low=4190.00, change_24h=-0.45, change_pts=-19.05, volume_24h=6120400, high_24h=4260.00, low_24h=4190.00, bid=4210.50, ask=4211.00, latency_ms=1.35, type="EQUITY", pe_ratio=31.2, market_cap_cr=1524100.0, fifty_two_week_high=4585.9, fifty_two_week_low=3312.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="1333", symbol="HDFCBANK", company_name="HDFC Bank Ltd", sector="Banking", exchange="NSE", price=1612.30, prev_close=1586.12, open_price=1590.00, day_high=1625.00, day_low=1590.00, change_24h=1.65, change_pts=26.18, volume_24h=28450800, high_24h=1625.00, low_24h=1590.00, bid=1612.00, ask=1612.50, latency_ms=1.62, type="EQUITY", pe_ratio=18.5, market_cap_cr=1228900.0, fifty_two_week_high=1794.0, fifty_two_week_low=1363.5, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="1594", symbol="INFY", company_name="Infosys Ltd", sector="IT Services", exchange="NSE", price=1845.60, prev_close=1828.78, open_price=1832.00, day_high=1865.00, day_low=1830.00, change_24h=0.92, change_pts=16.82, volume_24h=12150900, high_24h=1865.00, low_24h=1830.00, bid=1845.00, ask=1846.00, latency_ms=1.28, type="EQUITY", pe_ratio=26.8, market_cap_cr=765400.0, fifty_two_week_high=1991.4, fifty_two_week_low=1355.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="4963", symbol="ICICIBANK", company_name="ICICI Bank Ltd", sector="Banking", exchange="NSE", price=1178.90, prev_close=1165.50, open_price=1168.00, day_high=1190.00, day_low=1165.00, change_24h=1.15, change_pts=13.40, volume_24h=19450300, high_24h=1190.00, low_24h=1165.00, bid=1178.50, ask=1179.00, latency_ms=1.41, type="EQUITY", pe_ratio=17.2, market_cap_cr=827500.0, fifty_two_week_high=1257.8, fifty_two_week_low=930.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="3456", symbol="TATAMOTORS", company_name="Tata Motors Ltd", sector="Automotive", exchange="NSE", price=1042.15, prev_close=1053.74, open_price=1055.00, day_high=1060.00, day_low=1035.00, change_24h=-1.10, change_pts=-11.59, volume_24h=16200500, high_24h=1060.00, low_24h=1035.00, bid=1042.00, ask=1042.50, latency_ms=1.75, type="EQUITY", pe_ratio=10.4, market_cap_cr=383200.0, fifty_two_week_high=1179.0, fifty_two_week_low=593.5, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="3045", symbol="SBIN", company_name="State Bank of India", sector="Banking", exchange="NSE", price=824.50, prev_close=818.36, open_price=820.00, day_high=835.00, day_low=818.00, change_24h=0.75, change_pts=6.14, volume_24h=21450600, high_24h=835.00, low_24h=818.00, bid=824.00, ask=824.80, latency_ms=1.22, type="EQUITY", pe_ratio=11.2, market_cap_cr=735800.0, fifty_two_week_high=912.0, fifty_two_week_low=543.2, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="1660", symbol="ITC", company_name="ITC Ltd", sector="FMCG", exchange="NSE", price=492.70, prev_close=490.98, open_price=491.00, day_high=498.00, day_low=489.00, change_24h=0.35, change_pts=1.72, volume_24h=15200900, high_24h=498.00, low_24h=489.00, bid=492.50, ask=493.00, latency_ms=1.55, type="EQUITY", pe_ratio=28.1, market_cap_cr=615400.0, fifty_two_week_high=528.5, fifty_two_week_low=399.3, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="10604", symbol="BHARTIARTL", company_name="Bharti Airtel Ltd", sector="Telecom", exchange="NSE", price=1485.20, prev_close=1458.22, open_price=1465.00, day_high=1505.00, day_low=1460.00, change_24h=1.85, change_pts=26.98, volume_24h=8920400, high_24h=1505.00, low_24h=1460.00, bid=1485.00, ask=1485.50, latency_ms=1.30, type="EQUITY", pe_ratio=45.6, market_cap_cr=845100.0, fifty_two_week_high=1610.0, fifty_two_week_low=840.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="11483", symbol="LT", company_name="Larsen & Toubro Ltd", sector="Infrastructure", exchange="NSE", price=3620.40, prev_close=3597.02, open_price=3600.00, day_high=3680.00, day_low=3590.00, change_24h=0.65, change_pts=23.38, volume_24h=4120800, high_24h=3680.00, low_24h=3590.00, bid=3620.00, ask=3621.00, latency_ms=1.50, type="EQUITY", pe_ratio=34.8, market_cap_cr=497600.0, fifty_two_week_high=3919.9, fifty_two_week_low=2850.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="5900", symbol="AXISBANK", company_name="Axis Bank Ltd", sector="Banking", exchange="NSE", price=1180.30, prev_close=1189.82, open_price=1190.00, day_high=1205.00, day_low=1172.00, change_24h=-0.80, change_pts=-9.52, volume_24h=11200500, high_24h=1205.00, low_24h=1172.00, bid=1180.00, ask=1180.50, latency_ms=1.40, type="EQUITY", pe_ratio=13.9, market_cap_cr=364800.0, fifty_two_week_high=1339.6, fifty_two_week_low=934.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="1922", symbol="KOTAKBANK", company_name="Kotak Mahindra Bank", sector="Banking", exchange="NSE", price=1790.60, prev_close=1783.11, open_price=1785.00, day_high=1815.00, day_low=1775.00, change_24h=0.42, change_pts=7.49, volume_24h=5420300, high_24h=1815.00, low_24h=1775.00, bid=1790.00, ask=1791.00, latency_ms=1.65, type="EQUITY", pe_ratio=21.4, market_cap_cr=355900.0, fifty_two_week_high=1920.0, fifty_two_week_low=1544.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="1394", symbol="HINDUNILVR", company_name="Hindustan Unilever Ltd", sector="FMCG", exchange="NSE", price=2645.10, prev_close=2617.61, open_price=2620.00, day_high=2680.00, day_low=2620.00, change_24h=1.05, change_pts=27.49, volume_24h=3890200, high_24h=2680.00, low_24h=2620.00, bid=2645.00, ask=2646.00, latency_ms=1.38, type="EQUITY", pe_ratio=58.2, market_cap_cr=621500.0, fifty_two_week_high=2868.0, fifty_two_week_low=2170.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="10999", symbol="MARUTI", company_name="Maruti Suzuki India Ltd", sector="Automotive", exchange="NSE", price=12450.00, prev_close=12512.56, open_price=12500.00, day_high=12600.00, day_low=12380.00, change_24h=-0.50, change_pts=-62.56, volume_24h=1890400, high_24h=12600.00, low_24h=12380.00, bid=12448.00, ask=12452.00, latency_ms=1.52, type="EQUITY", pe_ratio=27.4, market_cap_cr=391400.0, fifty_two_week_high=13680.0, fifty_two_week_low=9250.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="3351", symbol="SUNPHARMA", company_name="Sun Pharma Industries Ltd", sector="Pharma", exchange="NSE", price=1710.80, prev_close=1687.18, open_price=1690.00, day_high=1735.00, day_low=1690.00, change_24h=1.40, change_pts=23.62, volume_24h=4890100, high_24h=1735.00, low_24h=1690.00, bid=1710.50, ask=1711.00, latency_ms=1.44, type="EQUITY", pe_ratio=38.6, market_cap_cr=410500.0, fifty_two_week_high=1830.0, fifty_two_week_low=1110.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="317", symbol="BAJFINANCE", company_name="Bajaj Finance Ltd", sector="Financial Services", exchange="NSE", price=6890.50, prev_close=6977.72, open_price=6980.00, day_high=7020.00, day_low=6840.00, change_24h=-1.25, change_pts=-87.22, volume_24h=2910300, high_24h=7020.00, low_24h=6840.00, bid=6890.00, ask=6891.00, latency_ms=1.70, type="EQUITY", pe_ratio=29.5, market_cap_cr=426100.0, fifty_two_week_high=7850.0, fifty_two_week_low=6375.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="3499", symbol="TATASTEEL", company_name="Tata Steel Ltd", sector="Metals", exchange="NSE", price=158.40, prev_close=154.84, open_price=155.00, day_high=162.00, day_low=154.50, change_24h=2.30, change_pts=3.56, volume_24h=34890200, high_24h=162.00, low_24h=154.50, bid=158.35, ask=158.45, latency_ms=1.18, type="EQUITY", pe_ratio=42.1, market_cap_cr=197800.0, fifty_two_week_high=184.6, fifty_two_week_low=114.6, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="500820", symbol="ASIANPAINT", company_name="Asian Paints Ltd", sector="Paints & Coatings", exchange="NSE", price=3045.50, prev_close=3031.86, open_price=3035.00, day_high=3070.00, day_low=3025.00, change_24h=0.45, change_pts=13.64, volume_24h=2150300, high_24h=3070.00, low_24h=3025.00, bid=3045.00, ask=3046.00, latency_ms=1.42, type="EQUITY", pe_ratio=52.1, market_cap_cr=285400.0, fifty_two_week_high=3380.0, fifty_two_week_low=2685.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="500114", symbol="TITAN", company_name="Titan Company Ltd", sector="Consumer Discretionary", exchange="NSE", price=3450.20, prev_close=3389.19, open_price=3395.00, day_high=3485.00, day_low=3410.00, change_24h=1.80, change_pts=61.01, volume_24h=1890200, high_24h=3485.00, low_24h=3410.00, bid=3450.00, ask=3451.00, latency_ms=1.36, type="EQUITY", pe_ratio=78.4, market_cap_cr=312500.0, fifty_two_week_high=3886.9, fifty_two_week_low=3055.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="507685", symbol="WIPRO", company_name="Wipro Ltd", sector="IT Services", exchange="NSE", price=542.80, prev_close=546.35, open_price=545.00, day_high=550.00, day_low=538.00, change_24h=-0.65, change_pts=-3.55, volume_24h=8450100, high_24h=550.00, low_24h=538.00, bid=542.50, ask=543.00, latency_ms=1.25, type="EQUITY", pe_ratio=22.8, market_cap_cr=278900.0, fifty_two_week_high=580.0, fifty_two_week_low=375.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="7229", symbol="HCLTECH", company_name="HCL Technologies Ltd", sector="IT Services", exchange="NSE", price=1760.50, prev_close=1742.00, open_price=1748.00, day_high=1775.00, day_low=1740.00, change_24h=1.06, change_pts=18.50, volume_24h=5120000, high_24h=1775.00, low_24h=1740.00, bid=1760.00, ask=1761.00, latency_ms=1.32, type="EQUITY", pe_ratio=28.5, market_cap_cr=492300.0, fifty_two_week_high=1850.0, fifty_two_week_low=1150.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="16669", symbol="BAJAJFINSV", company_name="Bajaj Finserv Ltd", sector="Financial Services", exchange="NSE", price=1840.25, prev_close=1825.10, open_price=1830.00, day_high=1855.00, day_low=1820.00, change_24h=0.83, change_pts=15.15, volume_24h=3120000, high_24h=1855.00, low_24h=1820.00, bid=1840.00, ask=1840.50, latency_ms=1.45, type="EQUITY", pe_ratio=34.2, market_cap_cr=298400.0, fifty_two_week_high=1950.0, fifty_two_week_low=1420.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="11630", symbol="NTPC", company_name="NTPC Ltd", sector="Power & Utilities", exchange="NSE", price=412.30, prev_close=405.80, open_price=408.00, day_high=416.00, day_low=406.00, change_24h=1.60, change_pts=6.50, volume_24h=18500000, high_24h=416.00, low_24h=406.00, bid=412.00, ask=412.50, latency_ms=1.15, type="EQUITY", pe_ratio=18.4, market_cap_cr=389400.0, fifty_two_week_high=440.0, fifty_two_week_low=230.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="2475", symbol="ONGC", company_name="Oil & Natural Gas Corp", sector="Energy", exchange="NSE", price=318.50, prev_close=312.40, open_price=314.00, day_high=322.00, day_low=313.00, change_24h=1.95, change_pts=6.10, volume_24h=24500000, high_24h=322.00, low_24h=313.00, bid=318.40, ask=318.60, latency_ms=1.20, type="EQUITY", pe_ratio=8.9, market_cap_cr=378200.0, fifty_two_week_high=345.0, fifty_two_week_low=170.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="14977", symbol="POWERGRID", company_name="Power Grid Corp of India", sector="Power & Utilities", exchange="NSE", price=334.80, prev_close=330.15, open_price=332.00, day_high=338.00, day_low=331.00, change_24h=1.41, change_pts=4.65, volume_24h=16200000, high_24h=338.00, low_24h=331.00, bid=334.70, ask=334.90, latency_ms=1.28, type="EQUITY", pe_ratio=19.2, market_cap_cr=315600.0, fifty_two_week_high=360.0, fifty_two_week_low=200.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="543320", symbol="ZOMATO", company_name="Zomato Ltd", sector="Internet & Services", exchange="NSE", price=258.40, prev_close=251.20, open_price=253.00, day_high=262.00, day_low=252.00, change_24h=2.87, change_pts=7.20, volume_24h=48500000, high_24h=262.00, low_24h=252.00, bid=258.30, ask=258.50, latency_ms=1.10, type="EQUITY", pe_ratio=110.0, market_cap_cr=234100.0, fifty_two_week_high=280.0, fifty_two_week_low=90.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="543940", symbol="JIOFIN", company_name="Jio Financial Services", sector="Financial Services", exchange="NSE", price=342.10, prev_close=338.50, open_price=340.00, day_high=346.00, day_low=339.00, change_24h=1.06, change_pts=3.60, volume_24h=22500000, high_24h=346.00, low_24h=339.00, bid=342.00, ask=342.20, latency_ms=1.15, type="EQUITY", pe_ratio=130.0, market_cap_cr=214500.0, fifty_two_week_high=395.0, fifty_two_week_low=205.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="500049", symbol="BEL", company_name="Bharat Electronics Ltd", sector="Defence & Aerospace", exchange="NSE", price=298.50, prev_close=292.10, open_price=294.00, day_high=302.00, day_low=293.00, change_24h=2.19, change_pts=6.40, volume_24h=18900000, high_24h=302.00, low_24h=293.00, bid=298.40, ask=298.60, latency_ms=1.18, type="EQUITY", pe_ratio=48.2, market_cap_cr=218900.0, fifty_two_week_high=340.0, fifty_two_week_low=130.0, timestamp=int(time.time()*1000)),
    IndianMarketTickerSchema(token="541154", symbol="HAL", company_name="Hindustan Aeronautics Ltd", sector="Defence & Aerospace", exchange="NSE", price=4780.00, prev_close=4690.00, open_price=4710.00, day_high=4820.00, day_low=4700.00, change_24h=1.92, change_pts=90.00, volume_24h=4200000, high_24h=4820.00, low_24h=4700.00, bid=4779.00, ask=4781.00, latency_ms=1.40, type="EQUITY", pe_ratio=42.5, market_cap_cr=324100.0, fifty_two_week_high=5670.0, fifty_two_week_low=1850.0, timestamp=int(time.time()*1000))
]

TICKER_YF_MAP = {
    "RELIANCE": "RELIANCE.NS",
    "TCS": "TCS.NS",
    "HDFCBANK": "HDFCBANK.NS",
    "INFY": "INFY.NS",
    "ICICIBANK": "ICICIBANK.NS",
    "BHARTIARTL": "BHARTIARTL.NS",
    "SBIN": "SBIN.NS",
    "ITC": "ITC.NS",
    "LT": "LT.NS",
    "HINDUNILVR": "HINDUNILVR.NS",
    "AXISBANK": "AXISBANK.NS",
    "KOTAKBANK": "KOTAKBANK.NS",
    "TATAMOTORS": "TATAMOTORS.NS",
    "MARUTI": "MARUTI.NS",
    "SUNPHARMA": "SUNPHARMA.NS",
    "BAJFINANCE": "BAJFINANCE.NS",
    "TATASTEEL": "TATASTEEL.NS",
    "ASIANPAINT": "ASIANPAINT.NS",
    "TITAN": "TITAN.NS",
    "WIPRO": "WIPRO.NS",
    "HCLTECH": "HCLTECH.NS",
    "BAJAJFINSV": "BAJAJFINSV.NS",
    "NTPC": "NTPC.NS",
    "ONGC": "ONGC.NS",
    "POWERGRID": "POWERGRID.NS",
    "COALINDIA": "COALINDIA.NS",
    "ADANIENT": "ADANIENT.NS",
    "ADANIPORTS": "ADANIPORTS.NS",
    "M&M": "M&M.NS",
    "NESTLEIND": "NESTLEIND.NS",
    "ULTRACEMCO": "ULTRACEMCO.NS",
    "JSWSTEEL": "JSWSTEEL.NS",
    "GRASIM": "GRASIM.NS",
    "TECHM": "TECHM.NS",
    "INDUSINDBK": "INDUSINDBK.NS",
    "CIPLA": "CIPLA.NS",
    "DRREDDY": "DRREDDY.NS",
    "APOLLOHOSP": "APOLLOHOSP.NS",
    "DIVISLAB": "DIVISLAB.NS",
    "BRITANNIA": "BRITANNIA.NS",
    "EICHERMOT": "EICHERMOT.NS",
    "TATACONSUM": "TATACONSUM.NS",
    "SBILIFE": "SBILIFE.NS",
    "HDFCLIFE": "HDFCLIFE.NS",
    "BPCL": "BPCL.NS",
    "HEROMOTOCO": "HEROMOTOCO.NS",
    "HINDALCO": "HINDALCO.NS",
    "SHREECEM": "SHREECEM.NS",
    "LTIM": "LTIM.NS",
    "BAJAJ-AUTO": "BAJAJ-AUTO.NS",
    "ZOMATO": "ZOMATO.NS",
    "JIOFIN": "JIOFIN.NS",
    "BEL": "BEL.NS",
    "HAL": "HAL.NS",
    "TRENT": "TRENT.NS",
    "VEDL": "VEDL.NS",
    "DLF": "DLF.NS",
    "IRCTC": "IRCTC.NS",
    "TATAPOWER": "TATAPOWER.NS",
    "INDIGO": "INDIGO.NS",
    "POLYCAB": "POLYCAB.NS",
    "PIDILITIND": "PIDILITIND.NS",
    "SIEMENS": "SIEMENS.NS",
    "DMART": "DMART.NS",
    "BANKBARODA": "BANKBARODA.NS",
    "PNB": "PNB.NS",
    "CANBK": "CANBK.NS",
    "NIFTY 50": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "FINNIFTY": "NIFTY_FIN_SERVICE.NS",
    "MIDCPNIFTY": "NIFTY_MIDCAP_100.NS",
    "SENSEX": "^BSESN"
}



from datetime import datetime, time as dtime, timedelta
try:
    import zoneinfo
    IST_TZ = zoneinfo.ZoneInfo("Asia/Kolkata")
except Exception:
    from datetime import timezone
    IST_TZ = timezone(timedelta(hours=5, minutes=30))

def get_indian_market_status() -> MarketStatusSchema:
    """Computes real-time Indian Stock Market session lifecycle using official NSE calendar & holidays."""
    now_ist = datetime.now(IST_OFFSET)
    today = now_ist.date()
    current_time = now_ist.time()
    cal_status = nse_calendar.get_session_status(now_ist)

    pre_open_start = dtime(9, 0)
    market_open = dtime(9, 15)
    market_close = dtime(15, 30)
    post_close_end = dtime(16, 0)

    time_str = now_ist.strftime("%d %b %Y, %I:%M:%S %p IST")
    status_code = str(cal_status["status"])
    holiday_name = nse_calendar.get_holiday_name(today)

    if status_code == "WEEKEND" or status_code == "HOLIDAY" or not nse_calendar.is_trading_day(today):
        next_open_day = nse_calendar.next_trading_day(today)
        next_open_dt = datetime.combine(next_open_day, market_open, tzinfo=IST_OFFSET)
        secs = int((next_open_dt - now_ist).total_seconds())
        phase = "EXCHANGE_HOLIDAY" if holiday_name else "WEEKEND_CLOSED"
        return MarketStatusSchema(
            status="HOLIDAY" if holiday_name else "WEEKEND",
            message=str(cal_status["description"]),
            current_time_ist=time_str,
            next_session_time_ist=next_open_dt.strftime("%a, %d %b %I:%M %p IST"),
            is_trading_day=False,
            is_market_open=False,
            session_phase=phase,
            seconds_to_next_session=max(0, secs),
        )

    if pre_open_start <= current_time < market_open:
        next_open_dt = datetime.combine(today, market_open, tzinfo=IST_OFFSET)
        secs = int((next_open_dt - now_ist).total_seconds())
        return MarketStatusSchema(
            status="PRE_OPEN",
            message=str(cal_status["description"]),
            current_time_ist=time_str,
            next_session_time_ist="09:15 AM IST (Regular Trading)",
            is_trading_day=True,
            is_market_open=False,
            session_phase="PRE_OPEN_DISCOVERY",
            seconds_to_next_session=max(0, secs),
        )
    elif market_open <= current_time < market_close:
        close_dt = datetime.combine(today, market_close, tzinfo=IST_OFFSET)
        secs = int((close_dt - now_ist).total_seconds())
        return MarketStatusSchema(
            status="OPEN",
            message=str(cal_status["description"]),
            current_time_ist=time_str,
            next_session_time_ist="03:30 PM IST (Market Close)",
            is_trading_day=True,
            is_market_open=True,
            session_phase="REGULAR_LIVE",
            seconds_to_next_session=max(0, secs),
        )
    elif market_close <= current_time < post_close_end:
        next_open_day = nse_calendar.next_trading_day(today)
        next_open_dt = datetime.combine(next_open_day, market_open, tzinfo=IST_OFFSET)
        secs = int((next_open_dt - now_ist).total_seconds())
        return MarketStatusSchema(
            status="POST_CLOSE",
            message="Post-market closing session & settlement price calculation.",
            current_time_ist=time_str,
            next_session_time_ist=next_open_dt.strftime("%a, %d %b %I:%M %p IST"),
            is_trading_day=True,
            is_market_open=False,
            session_phase="POST_MARKET",
            seconds_to_next_session=max(0, secs),
        )
    else:
        next_open_day = today if current_time < pre_open_start else nse_calendar.next_trading_day(today)
        next_open_dt = datetime.combine(next_open_day, market_open, tzinfo=IST_OFFSET)
        secs = int((next_open_dt - now_ist).total_seconds())
        return MarketStatusSchema(
            status="CLOSED",
            message="Market is closed. Showing Last Traded / Official Closing Price (LTP).",
            current_time_ist=time_str,
            next_session_time_ist=next_open_dt.strftime("%a, %d %b %I:%M %p IST"),
            is_trading_day=True,
            is_market_open=False,
            session_phase="AFTER_MARKET_AMO",
            seconds_to_next_session=max(0, secs),
        )


@router.get("/market-status", response_model=MarketStatusSchema)
async def get_market_status_endpoint() -> MarketStatusSchema:
    """Returns real-time Indian Stock Market session status, IST timestamp, and opening countdown."""
    return get_indian_market_status()


@router.get("/tickers", response_model=IndianMarketPayloadSchema)
async def get_indian_market_tickers(
    exchange: Optional[str] = Query(None, description="Filter by exchange: NSE or BSE"),
    redis_client: aioredis.Redis = Depends(get_redis_client),
) -> IndianMarketPayloadSchema:
    """Returns authentic market tickers from Redis live cache or verified CSV closes; fails explicitly under DATA_STRICT_MODE."""
    tickers: List[IndianMarketTickerSchema] = []
    data_source = "redis_live"
    is_simulated = False
    now_ms = int(time.time() * 1000)

    if redis_client is not None:
        try:
            cached_prices = await redis_client.hgetall("nse:latest_prices")
            if cached_prices:
                for _, tick_str in cached_prices.items():
                    data = json.loads(tick_str)
                    ts_val = int(data.get("timestamp", now_ms))
                    data["data_staleness_ms"] = max(0, now_ms - ts_val)
                    data.setdefault("data_source", "redis_live")
                    data.setdefault("is_simulated", False)
                    tickers.append(IndianMarketTickerSchema(**data))
        except Exception:
            pass

    if not tickers:
        from app.routers.websocket import manager
        if manager.live_state:
            for _, data in manager.live_state.items():
                src = str(data.get("data_source") or "ws_live_state")
                if settings.DATA_STRICT_MODE and src in ("disk_quote_cache", "historical_csv_close", "non_prod_reference"):
                    continue
                d = dict(data)
                ts_val = int(d.get("timestamp", now_ms))
                d["data_staleness_ms"] = max(0, now_ms - ts_val)
                d.setdefault("data_source", "ws_live_state")
                d.setdefault("is_simulated", False)
                tickers.append(IndianMarketTickerSchema(**d))
            if tickers:
                data_source = "ws_live_state"

    if not tickers:
        if settings.DATA_STRICT_MODE:
            raise HTTPException(
                status_code=503,
                detail="Live NSE/BSE tick cache unavailable in DATA_STRICT_MODE.",
            )
        # Non-strict fallback: hydrate from verified local historical close CSVs or labeled reference table
        meta_by_sym = {t.symbol.replace("-EQ", ""): t for t in DEFAULT_INDIAN_TICKERS}
        csv_hydrated: List[IndianMarketTickerSchema] = []
        for sym, meta in meta_by_sym.items():
            for cand in (f"{sym}-EQ.csv", f"{sym}.csv", f"macro/{sym.replace(' 50', '')}.csv"):
                fp = os.path.join(DATA_CACHE_DIR, cand)
                if os.path.exists(fp):
                    try:
                        df = pd.read_csv(fp).tail(2)
                        if len(df) >= 2:
                            last_c = float(df.iloc[-1]["Close"])
                            prev_c = float(df.iloc[-2]["Close"])
                            chg_pts = round(last_c - prev_c, 2)
                            chg_pct = round((chg_pts / prev_c) * 100.0, 2) if prev_c > 0 else 0.0
                            csv_hydrated.append(
                                meta.model_copy(
                                    update={
                                        "price": round(last_c, 2),
                                        "prev_close": round(prev_c, 2),
                                        "open_price": round(float(df.iloc[-1].get("Open", last_c)), 2),
                                        "day_high": round(float(df.iloc[-1].get("High", last_c)), 2),
                                        "day_low": round(float(df.iloc[-1].get("Low", last_c)), 2),
                                        "volume_24h": int(df.iloc[-1].get("Volume", 0)),
                                        "change_pts": chg_pts,
                                        "change_24h": chg_pct,
                                        "is_simulated": True,
                                        "data_source": "historical_csv_close",
                                        "data_staleness_ms": 0,
                                        "timestamp": now_ms,
                                    }
                                )
                            )
                            break
                    except Exception:
                        pass
        if csv_hydrated:
            tickers = csv_hydrated
            data_source = "historical_csv_close"
            is_simulated = True
        else:
            tickers = [
                t.model_copy(update={"is_simulated": True, "data_source": "non_prod_reference", "data_staleness_ms": 0})
                for t in DEFAULT_INDIAN_TICKERS
            ]
            data_source = "non_prod_reference"
            is_simulated = True

    if exchange:
        ex = exchange.upper()
        if ex == "BSE":
            bse_filtered = [t for t in tickers if t.symbol == "SENSEX" or (t.exchange or "").upper() == "BSE"]
            tickers = bse_filtered or tickers
        elif ex == "NSE":
            tickers = [t for t in tickers if t.symbol != "SENSEX"]

    avg_latency = round(sum(t.latency_ms for t in tickers) / len(tickers), 2) if tickers else 1.20

    return IndianMarketPayloadSchema(
        exchange=f"{exchange.upper() if exchange else 'NSE / BSE'} INDIA",
        timestamp=datetime.now(IST_OFFSET).isoformat(),
        latency_avg_ms=avg_latency,
        market_status=get_indian_market_status(),
        is_simulated=is_simulated or any(bool(t.is_simulated) for t in tickers),
        data_source=data_source,
        tickers=tickers,
    )



@router.get("/search", response_model=List[SecuritySearchItemSchema])
async def search_indian_stocks(
    query: str = Query(..., min_length=1, description="Stock symbol, name, ISIN, or scrip code"),
    exchange: Optional[str] = Query("ALL", description="Filter exchange: ALL, NSE, or BSE"),
    limit: int = Query(25, ge=1, le=100),
    pg_pool=Depends(get_pg_pool)
) -> List[SecuritySearchItemSchema]:
    """
    Fast autocomplete search across all NSE and BSE listed stocks in PostgreSQL or memory cache.
    """
    clean_q = query.strip().upper()
    results: List[SecuritySearchItemSchema] = []

    # 1. Try PostgreSQL securities_master table
    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                exch_filter = exchange.upper() if exchange and exchange.upper() in ["NSE", "BSE"] else None
                sql = """
                    SELECT symbol, exchange, company_name, sector, scrip_code, isin
                    FROM securities_master
                    WHERE (UPPER(symbol) LIKE $1 OR UPPER(company_name) LIKE $1 OR isin LIKE $1 OR scrip_code LIKE $1)
                      AND ($2::text IS NULL OR exchange = $2)
                    ORDER BY
                        CASE WHEN UPPER(symbol) = $3 THEN 1
                             WHEN UPPER(symbol) LIKE $4 THEN 2
                             ELSE 3 END,
                        market_cap_cr DESC
                    LIMIT $5;
                """
                rows = await conn.fetch(
                    sql,
                    f"%{clean_q}%",
                    exch_filter,
                    clean_q,
                    f"{clean_q}%",
                    int(limit),
                )
                for r in rows:
                    sym = r["symbol"]
                    ex = r["exchange"]
                    yf_sym = f"{sym}.NS" if ex == "NSE" else f"{r['scrip_code'] or sym}.BO"
                    results.append(
                        SecuritySearchItemSchema(
                            symbol=sym,
                            exchange=ex,
                            company_name=r["company_name"],
                            sector=r["sector"] or "Equities",
                            scrip_code=r["scrip_code"],
                            isin=r["isin"],
                            yf_symbol=yf_sym
                        )
                    )
                if results:
                    return results
        except Exception as e:
            logging.warning(f"Error querying securities_master DB in search: {e}")

    # 2. In-memory Fallback matching
    for t in DEFAULT_INDIAN_TICKERS:
        sym_clean = t.symbol.replace("-EQ", "")
        if clean_q in sym_clean or (t.company_name and clean_q in t.company_name.upper()):
            ex = "BSE" if sym_clean == "SENSEX" else "NSE"
            if exchange and exchange.upper() != "ALL" and exchange.upper() != ex:
                continue
            yf_sym = TICKER_YF_MAP.get(t.symbol, f"{sym_clean}.NS")
            results.append(
                SecuritySearchItemSchema(
                    symbol=sym_clean,
                    exchange=ex,
                    company_name=t.company_name or sym_clean,
                    sector=t.sector or "Equities",
                    scrip_code=t.token,
                    isin=None,
                    yf_symbol=yf_sym
                )
            )

    return results[:limit]


@router.get("/securities", response_model=SecuritiesCatalogPayloadSchema)
async def list_securities_catalog(
    exchange: Optional[str] = Query("ALL", description="Filter by exchange: ALL, NSE, BSE"),
    sector: Optional[str] = Query(None, description="Filter by sector name"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    pg_pool=Depends(get_pg_pool)
) -> SecuritiesCatalogPayloadSchema:
    """Returns paginated catalog of all active NSE/BSE listed stocks."""
    offset = (page - 1) * page_size
    items: List[SecurityMasterSchema] = []
    total = 0

    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                exch_filter = exchange.upper() if exchange and exchange.upper() in ["NSE", "BSE"] else None
                sector_filter = sector if sector and sector.upper() != "ALL" else None

                count_sql = """
                    SELECT COUNT(*) FROM securities_master
                    WHERE is_active = TRUE
                      AND ($1::text IS NULL OR exchange = $1)
                      AND ($2::text IS NULL OR sector = $2);
                """
                total = await conn.fetchval(count_sql, exch_filter, sector_filter)

                query_sql = """
                    SELECT symbol, exchange, scrip_code, isin, company_name, sector, industry, is_active, market_cap_cr
                    FROM securities_master
                    WHERE is_active = TRUE
                      AND ($1::text IS NULL OR exchange = $1)
                      AND ($2::text IS NULL OR sector = $2)
                    ORDER BY market_cap_cr DESC, symbol ASC
                    LIMIT $3 OFFSET $4;
                """
                rows = await conn.fetch(query_sql, exch_filter, sector_filter, int(page_size), int(offset))
                for r in rows:
                    items.append(
                        SecurityMasterSchema(
                            symbol=r["symbol"],
                            exchange=r["exchange"],
                            scrip_code=r["scrip_code"],
                            isin=r["isin"],
                            company_name=r["company_name"],
                            sector=r["sector"],
                            industry=r["industry"],
                            is_active=r["is_active"],
                            market_cap_cr=r["market_cap_cr"]
                        )
                    )
        except Exception as e:
            logging.warning(f"Error fetching securities catalog: {e}")

    # Fallback to default list if DB is empty
    if not items:
        for t in DEFAULT_INDIAN_TICKERS:
            sym_clean = t.symbol.replace("-EQ", "")
            ex = "BSE" if sym_clean == "SENSEX" else "NSE"
            if exchange and exchange.upper() != "ALL" and exchange.upper() != ex:
                continue
            if sector and sector.upper() != "ALL" and t.sector != sector:
                continue
            items.append(
                SecurityMasterSchema(
                    symbol=sym_clean,
                    exchange=ex,
                    scrip_code=t.token,
                    isin=None,
                    company_name=t.company_name or sym_clean,
                    sector=t.sector,
                    is_active=True,
                    market_cap_cr=t.market_cap_cr
                )
            )
        total = len(items)
        items = items[offset:offset + page_size]

    return SecuritiesCatalogPayloadSchema(
        total_count=total,
        page=page,
        page_size=page_size,
        securities=items
    )


@router.get("/history/{symbol}", response_model=HistoricalSeriesPayloadSchema)
async def get_historical_candles(
    symbol: str,
    exchange: Optional[str] = Query("NSE", description="Exchange: NSE or BSE"),
    period: str = Query("1y", description="Timeframe: 1mo, 3mo, 6mo, 1y, 2y, 5y"),
    force_refresh: bool = Query(False, description="Force re-fetch from Yahoo Finance into PostgreSQL"),
    pg_pool=Depends(get_pg_pool)
) -> HistoricalSeriesPayloadSchema:
    """
    Returns historical daily OHLCV price candles for any Indian stock on NSE or BSE.
    Direct Database Architecture: Queries PostgreSQL historical table first for sub-5ms latency;
    if missing or stale, automatically triggers direct Yahoo Finance sync into PostgreSQL.
    """
    clean_sym = symbol.replace("-EQ", "").strip().upper()
    ex = exchange.upper() if exchange else "NSE"
    company_name = clean_sym
    candles: List[HistoricalCandleSchema] = []

    # 1. Direct DB Query First (Sub-5ms response)
    if pg_pool is not None and not force_refresh:
        try:
            async with pg_pool.acquire() as conn:
                # Find metadata
                meta = await conn.fetchrow(
                    "SELECT company_name FROM securities_master WHERE symbol = $1 AND exchange = $2 LIMIT 1",
                    clean_sym, ex
                )
                if meta and meta["company_name"]:
                    company_name = meta["company_name"]

                rows = await conn.fetch(
                    """
                    SELECT date, open_price, high_price, low_price, close_price, volume, pct_change
                    FROM historical_stock_data
                    WHERE symbol = $1 AND exchange = $2
                    ORDER BY date ASC
                    """,
                    clean_sym, ex
                )
                if rows and len(rows) >= 20:
                    for r in rows:
                        candles.append(
                            HistoricalCandleSchema(
                                symbol=clean_sym,
                                exchange=ex,
                                date=str(r["date"]),
                                open_price=float(r["open_price"]),
                                high_price=float(r["high_price"]),
                                low_price=float(r["low_price"]),
                                close_price=float(r["close_price"]),
                                volume=int(r["volume"]),
                                pct_change=float(r["pct_change"])
                            )
                        )
        except Exception as e:
            logging.warning(f"DB read error for {clean_sym} history: {e}")

    # 2. If not found in DB or force_refresh requested, use direct Yahoo Finance Engine to sync into PostgreSQL
    if not candles:
        for t in DEFAULT_INDIAN_TICKERS:
            if t.symbol.replace("-EQ", "") == clean_sym:
                company_name = t.company_name or clean_sym
                break

        # Trigger direct sync into PostgreSQL
        sync_res = await yahoo_db_engine.sync_single_stock_to_db(
            symbol=clean_sym,
            exchange=ex,
            period=period,
            force_full=force_refresh
        )
        
        # Read back freshly persisted candles from PostgreSQL
        if pg_pool is not None:
            try:
                async with pg_pool.acquire() as conn:
                    rows = await conn.fetch(
                        """
                        SELECT date, open_price, high_price, low_price, close_price, volume, pct_change
                        FROM historical_stock_data
                        WHERE symbol = $1 AND exchange = $2
                        ORDER BY date ASC
                        """,
                        clean_sym, ex
                    )
                    for r in rows:
                        candles.append(
                            HistoricalCandleSchema(
                                symbol=clean_sym,
                                exchange=ex,
                                date=str(r["date"]),
                                open_price=float(r["open_price"]),
                                high_price=float(r["high_price"]),
                                low_price=float(r["low_price"]),
                                close_price=float(r["close_price"]),
                                volume=int(r["volume"]),
                                pct_change=float(r["pct_change"])
                            )
                        )
            except Exception as e:
                logging.warning(f"Error reading back freshly synced DB candles: {e}")

    # 3. In-Memory Yahoo Finance fallback if DB is offline
    if not candles:
        df = yahoo_db_engine.fetch_ohlcv_from_yahoo(clean_sym, ex, period=period)
        if df is not None and not df.empty:
            for _, row in df.iterrows():
                try:
                    dt_str = str(row["Date"].date()) if hasattr(row["Date"], "date") else str(row["Date"])[:10]
                    close_p = float(row["Close"] if "Close" in row else row["Adj Close"])
                    open_p = float(row["Open"]) if "Open" in row else close_p
                    high_p = float(row["High"]) if "High" in row else close_p
                    low_p = float(row["Low"]) if "Low" in row else close_p
                    vol = int(row["Volume"]) if "Volume" in row else 100000
                    pct = round(((close_p - open_p) / open_p) * 100, 2) if open_p > 0 else 0.0

                    candles.append(
                        HistoricalCandleSchema(
                            symbol=clean_sym,
                            exchange=ex,
                            date=dt_str,
                            open_price=round(open_p, 2),
                            high_price=round(high_p, 2),
                            low_price=round(low_p, 2),
                            close_price=round(close_p, 2),
                            volume=vol,
                            pct_change=pct
                        )
                    )
                except Exception:
                    continue

    # 4. Verified local adjusted CSV cache (zero synthetic random fallback)
    if not candles:
        csv_candidates = [
            os.path.join(DATA_CACHE_DIR, f"{clean_sym}-EQ.csv"),
            os.path.join(DATA_CACHE_DIR, f"{clean_sym}.csv"),
            os.path.join(DATA_CACHE_DIR, "macro", f"{clean_sym.replace(' 50', '')}.csv"),
        ]
        for csv_path in csv_candidates:
            if os.path.exists(csv_path):
                try:
                    df_csv = pd.read_csv(csv_path)
                    if "Date" in df_csv.columns and "Close" in df_csv.columns:
                        tail_n = {"1mo": 25, "3mo": 70, "6mo": 130, "1y": 255, "2y": 510, "5y": 1265}.get(period, 255)
                        df_csv = df_csv.tail(tail_n)
                        prev_c = None
                        for _, row in df_csv.iterrows():
                            c_p = float(row["Close"])
                            o_p = float(row.get("Open", c_p))
                            h_p = float(row.get("High", c_p))
                            l_p = float(row.get("Low", c_p))
                            vol = int(row.get("Volume", 0))
                            pct = round(((c_p - prev_c) / prev_c) * 100.0, 2) if prev_c and prev_c > 0 else 0.0
                            prev_c = c_p
                            candles.append(
                                HistoricalCandleSchema(
                                    symbol=clean_sym,
                                    exchange=ex,
                                    date=str(row["Date"])[:10],
                                    open_price=round(o_p, 2),
                                    high_price=round(h_p, 2),
                                    low_price=round(l_p, 2),
                                    close_price=round(c_p, 2),
                                    volume=vol,
                                    pct_change=pct,
                                )
                            )
                        if candles:
                            break
                except Exception as exc:
                    logging.warning(f"Local CSV read failed for {clean_sym}: {exc}")

    if not candles:
        raise HTTPException(
            status_code=503,
            detail=f"Authentic OHLCV history unavailable for {clean_sym} ({ex}).",
        )

    # Update or append today's candle strictly from live broker/WS feed state (never synthetic static prices)
    if candles:
        try:
            today_str = datetime.now(IST_OFFSET).strftime("%Y-%m-%d")
            from app.routers.websocket import manager
            live_info = manager.live_state.get(clean_sym) or manager.live_state.get(clean_sym.replace("-EQ", ""))
            if live_info and not live_info.get("is_simulated", False):
                curr_price = float(live_info["price"])
                curr_high = float(live_info.get("day_high", curr_price))
                curr_low = float(live_info.get("day_low", curr_price))
                curr_vol = int(live_info.get("volume_24h", 0))
                if candles[-1].date < today_str:
                    candles.append(
                        HistoricalCandleSchema(
                            symbol=clean_sym,
                            exchange=ex,
                            date=today_str,
                            open_price=round(float(live_info.get("open_price", curr_price)), 2),
                            high_price=curr_high,
                            low_price=curr_low,
                            close_price=curr_price,
                            volume=curr_vol,
                            pct_change=round(float(live_info.get("change_24h", 0.0)), 2),
                        )
                    )
                elif candles[-1].date == today_str:
                    candles[-1].close_price = curr_price
                    candles[-1].high_price = max(candles[-1].high_price, curr_high, curr_price)
                    candles[-1].low_price = min(candles[-1].low_price, curr_low, curr_price)
                    candles[-1].pct_change = round(float(live_info.get("change_24h", candles[-1].pct_change)), 2)
        except Exception:
            pass

    return HistoricalSeriesPayloadSchema(
        symbol=clean_sym,
        exchange=ex,
        company_name=company_name,
        period=period,
        candles=candles
    )


@router.get("/sectors", response_model=List[NiftySectorSummarySchema])
async def get_nifty_sector_breakdown() -> List[NiftySectorSummarySchema]:
    """Returns sector-wise aggregated performance breakdown for NIFTY and BSE companies."""
    sector_groups: Dict[str, List[IndianMarketTickerSchema]] = {}
    for t in DEFAULT_INDIAN_TICKERS:
        s = t.sector or "Equities"
        if s not in sector_groups:
            sector_groups[s] = []
        sector_groups[s].append(t)

    summaries = []
    total_mcap = sum(t.market_cap_cr or 10000 for t in DEFAULT_INDIAN_TICKERS)

    for sector, items in sector_groups.items():
        if sector == "Index":
            continue
        avg_chg = round(sum(t.change_24h for t in items) / len(items), 2)
        top_item = max(items, key=lambda x: x.change_24h)
        sec_mcap = sum(t.market_cap_cr or 10000 for t in items)
        weight = round((sec_mcap / total_mcap) * 100, 1)

        summaries.append(
            NiftySectorSummarySchema(
                sector_name=sector,
                total_companies=len(items),
                avg_change_24h=avg_chg,
                top_performer=f"{top_item.symbol.replace('-EQ', '')} ({'+' if top_item.change_24h >= 0 else ''}{top_item.change_24h}%)",
                market_cap_weight_pct=weight
            )
        )

    return summaries


@router.get("/db-stats", response_model=DBSyncStatsSchema)
async def get_database_cache_stats() -> DBSyncStatsSchema:
    """
    Returns real-time PostgreSQL database caching statistics and health:
    Total registered securities, total cached OHLCV candles, date ranges, and top stored instruments.
    """
    stats = await yahoo_db_engine.get_db_cache_statistics()
    return DBSyncStatsSchema(**stats)


@router.post("/sync-single/{symbol}", response_model=SyncSingleStockResponseSchema)
async def sync_single_stock_from_yahoo(
    symbol: str,
    exchange: Optional[str] = Query("NSE", description="Exchange: NSE or BSE"),
    period: str = Query("1y", description="Timeframe: 1mo, 3mo, 6mo, 1y, 2y, 5y"),
    force_full: bool = Query(False, description="Force full re-download instead of incremental sync")
) -> SyncSingleStockResponseSchema:
    """
    Triggers an immediate incremental or full sync of OHLCV candles directly from Yahoo Finance
    into the PostgreSQL historical_stock_data table for a specific company ticker.
    """
    clean_sym = symbol.replace("-EQ", "").strip().upper()
    ex = exchange.upper() if exchange else "NSE"
    
    result = await yahoo_db_engine.sync_single_stock_to_db(
        symbol=clean_sym,
        exchange=ex,
        period=period,
        force_full=force_full
    )
    return SyncSingleStockResponseSchema(**result)


@router.post("/sync-yahoo-db", response_model=DirectDBSyncResponseSchema)
async def trigger_direct_yahoo_database_sync(
    exchange: Optional[str] = Query("ALL", description="Exchange filter: ALL, NSE, BSE"),
    period: str = Query("1y", description="Timeframe: 1mo, 6mo, 1y, 2y"),
    workers: int = Query(6, ge=1, le=16, description="Parallel worker threads")
) -> DirectDBSyncResponseSchema:
    """
    Directly connects Yahoo Finance to PostgreSQL and triggers parallel batch synchronization
    of historical OHLCV series for all active securities in securities_master.
    """
    ex_filter = None if exchange.upper() == "ALL" else exchange.upper()
    result = await yahoo_db_engine.batch_sync_all_securities(
        exchange=ex_filter,
        period=period,
        max_workers=workers
    )
    return DirectDBSyncResponseSchema(**result)


async def _sync_exchange_master_worker(pg_pool):
    """Background task to sync active listed symbols from official NSE EQUITY_L.csv and BSE into PostgreSQL."""
    if pg_pool is None:
        return
    try:
        logging.info("Starting background sync of NSE master list from archives.nseindia.com...")
        res = requests.get(NSE_EQUITY_L_URL, headers=HTTP_HEADERS, timeout=15)
        if res.status_code == 200:
            df = pd.read_csv(io.StringIO(res.text))
            df = df[df["SERIES"] == "EQ"].copy()
            records = []
            for _, row in df.iterrows():
                sym = str(row.get("SYMBOL", "")).strip()
                name = str(row.get("NAME OF COMPANY", sym)).strip()
                isin = str(row.get("ISIN NUMBER", "")).strip()
                if sym:
                    records.append((sym, "NSE", name, "Equities", isin, True))
            if records:
                async with pg_pool.acquire() as conn:
                    await conn.executemany(
                        """
                        INSERT INTO securities_master (symbol, exchange, company_name, sector, isin, is_active)
                        VALUES ($1, $2, $3, $4, $5, $6)
                        ON CONFLICT (symbol, exchange) DO UPDATE
                        SET company_name = EXCLUDED.company_name, isin = EXCLUDED.isin, is_active = EXCLUDED.is_active
                        """,
                        records,
                    )
                logging.info(f"Successfully synced {len(records)} NSE equities into securities_master DB.")
    except Exception as e:
        logging.warning(f"Error during NSE master sync: {e}")

    try:
        bse_res = requests.get(BSE_COMPANIES_URL, headers=HTTP_HEADERS, timeout=15)
        if bse_res.status_code == 200 and "," in bse_res.text:
            bdf = pd.read_csv(io.StringIO(bse_res.text))
            bse_records = []
            sym_col = next((c for c in bdf.columns if "security id" in c.lower() or "symbol" in c.lower()), None)
            code_col = next((c for c in bdf.columns if "security code" in c.lower() or "scrip" in c.lower()), None)
            name_col = next((c for c in bdf.columns if "security name" in c.lower() or "company" in c.lower()), None)
            isin_col = next((c for c in bdf.columns if "isin" in c.lower()), None)
            if sym_col:
                for _, row in bdf.iterrows():
                    sym = str(row.get(sym_col, "")).strip().upper()
                    if not sym or sym == "NAN":
                        continue
                    code = str(row.get(code_col, "")).strip() if code_col else None
                    name = str(row.get(name_col, sym)).strip() if name_col else sym
                    isin = str(row.get(isin_col, "")).strip() if isin_col else None
                    bse_records.append((sym, "BSE", code, name, "Equities", isin, True))
            if bse_records:
                async with pg_pool.acquire() as conn:
                    await conn.executemany(
                        """
                        INSERT INTO securities_master (symbol, exchange, scrip_code, company_name, sector, isin, is_active)
                        VALUES ($1, $2, $3, $4, $5, $6, $7)
                        ON CONFLICT (symbol, exchange) DO UPDATE
                        SET scrip_code = EXCLUDED.scrip_code, company_name = EXCLUDED.company_name, isin = EXCLUDED.isin, is_active = EXCLUDED.is_active
                        """,
                        bse_records,
                    )
                logging.info(f"Successfully synced {len(bse_records)} BSE equities into securities_master DB.")
    except Exception as e:
        logging.warning(f"Error during BSE master sync: {e}")


@router.post("/sync-master", response_model=MasterSyncResponseSchema)
async def sync_securities_master(
    background_tasks: BackgroundTasks,
    pg_pool=Depends(get_pg_pool),
) -> MasterSyncResponseSchema:
    """
    Triggers an asynchronous synchronization of active NSE and BSE equities and reports live database counts.
    """
    nse_count = 0
    bse_count = 0
    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                nse_count = int(await conn.fetchval("SELECT COUNT(*) FROM securities_master WHERE exchange = 'NSE' AND is_active = TRUE") or 0)
                bse_count = int(await conn.fetchval("SELECT COUNT(*) FROM securities_master WHERE exchange = 'BSE' AND is_active = TRUE") or 0)
        except Exception as exc:
            logging.warning(f"Count query failed before master sync: {exc}")

    background_tasks.add_task(_sync_exchange_master_worker, pg_pool)
    return MasterSyncResponseSchema(
        status="ACCEPTED",
        nse_count=nse_count,
        bse_count=bse_count,
        message="Exchange master synchronization task dispatched to background worker.",
    )


# ============================================================================
# LIVE STOCK OVERVIEW & SURVEILLANCE (truthful, cached, explicit unavailable)
# ============================================================================

_NSE_LIVE_CACHE: Dict[str, Dict[str, Any]] = {}

CIRCUIT_BAND_PCT_DEFAULT = 10.0
NSE_FII_DII_URL = "https://www.nseindia.com/api/fiidiiTradeReact"
NSE_FO_BAN_URL = "https://archives.nseindia.com/content/fo/fo_secban.csv"
NSE_ASM_URL = "https://www.nseindia.com/api/reportASM?csv=true"
NSE_GSM_URL = "https://www.nseindia.com/api/reportGSM?csv=true"
NSE_LIVE_HEADERS = {
    **HTTP_HEADERS,
    "Accept": "application/json, text/csv, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}


def _cache_get(key: str, ttl_secs: float) -> Optional[Any]:
    entry = _NSE_LIVE_CACHE.get(key)
    if entry and (time.time() - float(entry.get("ts", 0.0))) <= ttl_secs:
        return entry.get("value")
    return None


def _cache_set(key: str, value: Any) -> None:
    _NSE_LIVE_CACHE[key] = {"ts": time.time(), "value": value}


def _canonical_nse_symbol(symbol: str) -> str:
    clean = symbol.replace("-EQ", "").strip().upper()
    if clean in ("NIFTY50", "NIFTY_50"):
        return "NIFTY 50"
    if clean == "NIFTY":
        return "NIFTY 50"
    if clean in ("NIFTYBANK", "BANK NIFTY"):
        return "BANKNIFTY"
    return clean


def _resolve_yf_symbol(clean_sym: str) -> str:
    if clean_sym in TICKER_YF_MAP:
        return TICKER_YF_MAP[clean_sym]
    return resolve_yahoo_symbol(clean_sym)


def _get_live_state_tick(clean_sym: str) -> Optional[Dict[str, Any]]:
    try:
        from app.routers.websocket import manager
    except Exception:
        return None
    keys = [clean_sym]
    if clean_sym == "NIFTY 50":
        keys.extend(["NIFTY50", "NIFTY", "NIFTY 50"])
    if clean_sym == "BANKNIFTY":
        keys.extend(["NIFTYBANK"])
    for key in keys:
        tick = manager.live_state.get(key)
        if tick and float(tick.get("price", 0.0) or 0.0) > 0.0:
            return dict(tick)
    return None


def _safe_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        num = float(value)
        if not np.isfinite(num):
            return None
        return num
    except Exception:
        return None


def _safe_int(value: Any) -> Optional[int]:
    num = _safe_float(value)
    return int(num) if num is not None else None


def _fetch_fii_dii_live() -> Dict[str, Any]:
    """Fetches the latest NSE FII/DII cash-market net flows. Raises on failure."""
    sess = requests.Session()
    try:
        sess.get("https://www.nseindia.com", headers=NSE_LIVE_HEADERS, timeout=8)
    except Exception:
        pass
    resp = sess.get(NSE_FII_DII_URL, headers=NSE_LIVE_HEADERS, timeout=10)
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, list) or not payload:
        raise ValueError("Empty FII/DII payload from NSE")

    by_date: Dict[str, Dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_date = str(item.get("date") or "").strip()
        if not raw_date:
            continue
        cat = str(item.get("category") or "").upper()
        net = _safe_float(item.get("netValue"))
        if net is None:
            buy = _safe_float(item.get("buyValue"))
            sell = _safe_float(item.get("sellValue"))
            if buy is not None and sell is not None:
                net = round(buy - sell, 2)
        if net is None:
            continue
        iso_date = raw_date
        for fmt in ("%d-%b-%Y", "%d-%b-%y", "%d-%m-%Y"):
            try:
                from datetime import datetime as _dt
                iso_date = _dt.strptime(raw_date, fmt).strftime("%Y-%m-%d")
                break
            except ValueError:
                continue
        row = by_date.setdefault(iso_date, {"date": iso_date})
        if "FII" in cat or "FPI" in cat:
            row["fii_net"] = round(net, 2)
        elif "DII" in cat:
            row["dii_net"] = round(net, 2)

    if not by_date:
        raise ValueError("No parseable FII/DII rows in NSE payload")
    latest_date = sorted(by_date.keys())[-1]
    row = by_date[latest_date]
    if row.get("fii_net") is None and row.get("dii_net") is None:
        raise ValueError("Latest FII/DII row missing both FII and DII net values")
    return {
        "date": latest_date,
        "fii_net": row.get("fii_net"),
        "dii_net": row.get("dii_net"),
        "available": True,
        "source": "nse_fiidiiTradeReact",
        "reason": None,
    }


def _load_cached_fii_dii() -> Optional[Dict[str, Any]]:
    csv_path = os.path.join(DATA_CACHE_DIR, "macro", "FII_DII.csv")
    if not os.path.exists(csv_path):
        return None
    try:
        df = pd.read_csv(csv_path)
        if df.empty or "Date" not in df.columns:
            return None
        row = df.dropna(subset=["Date"]).iloc[-1]
        fii_net = _safe_float(row.get("fii_net"))
        dii_net = _safe_float(row.get("dii_net"))
        if fii_net is None and dii_net is None:
            return None
        return {
            "date": str(row.get("Date"))[:10],
            "fii_net": round(fii_net, 2) if fii_net is not None else None,
            "dii_net": round(dii_net, 2) if dii_net is not None else None,
            "available": True,
            "source": "local_cache_fii_dii_csv",
            "reason": None,
        }
    except Exception:
        return None


def get_fii_dii_snapshot() -> Dict[str, Any]:
    cached = _cache_get("fii_dii", 600.0)
    if cached is not None:
        return cached
    try:
        result = _fetch_fii_dii_live()
        _cache_set("fii_dii", result)
        return result
    except Exception as exc:
        logging.warning(f"Live FII/DII fetch failed: {exc}")
        fallback = _load_cached_fii_dii()
        if fallback is not None:
            _cache_set("fii_dii", fallback)
            return fallback
        result = {
            "date": None,
            "fii_net": None,
            "dii_net": None,
            "available": False,
            "source": None,
            "reason": f"Live NSE FII/DII feed unavailable: {type(exc).__name__}",
        }
        return result


def _fetch_yahoo_bundle_sync(clean_sym: str) -> Dict[str, Any]:
    """Blocking Yahoo Finance fetch for live quote OHLCV, fundamentals and option-chain metrics."""
    yf_sym = _resolve_yf_symbol(clean_sym)
    tk = yf.Ticker(yf_sym)

    quote: Dict[str, Any] = {}
    history_df: Optional[pd.DataFrame] = None
    try:
        history_df = tk.history(period="6mo", interval="1d", auto_adjust=False)
        if history_df is not None and isinstance(history_df.columns, pd.MultiIndex):
            history_df.columns = [c[0] for c in history_df.columns]
    except Exception as exc:
        logging.warning(f"Yahoo history fetch failed for {clean_sym}: {exc}")
        history_df = None

    try:
        fi = tk.fast_info
        def _fi(key: str) -> Optional[float]:
            try:
                return _safe_float(fi[key])
            except Exception:
                try:
                    return _safe_float(getattr(fi, key, None))
                except Exception:
                    return None
        quote.update({
            "last_price": _fi("last_price"),
            "prev_close": _fi("previous_close"),
            "open": _fi("open"),
            "high": _fi("day_high"),
            "low": _fi("day_low"),
            "volume": _fi("last_volume"),
            "fifty_two_week_high": _fi("fifty_two_week_high"),
            "fifty_two_week_low": _fi("fifty_two_week_low"),
        })
        quote = {k: v for k, v in quote.items() if v is not None}
    except Exception:
        pass

    closes: List[float] = []
    if history_df is not None and not history_df.empty:
        closes = [float(x) for x in pd.to_numeric(history_df["Close"], errors="coerce").dropna().tolist()]
        if closes:
            last_row = history_df.iloc[-1]
            quote.setdefault("last_price", _safe_float(last_row.get("Close")))
            if len(closes) >= 2:
                quote.setdefault("prev_close", closes[-2])
            quote.setdefault("open", _safe_float(last_row.get("Open")))
            quote.setdefault("high", _safe_float(last_row.get("High")))
            quote.setdefault("low", _safe_float(last_row.get("Low")))
            quote.setdefault("volume", _safe_float(last_row.get("Volume")))
        # 52-week range from daily highs/lows over the last ~252 sessions
        tail = history_df.tail(252)
        try:
            q_hi = pd.to_numeric(tail["High"], errors="coerce").max()
            q_lo = pd.to_numeric(tail["Low"], errors="coerce").min()
            if _safe_float(q_hi) is not None:
                quote.setdefault("fifty_two_week_high", _safe_float(q_hi))
            if _safe_float(q_lo) is not None:
                quote.setdefault("fifty_two_week_low", _safe_float(q_lo))
        except Exception:
            pass
    # Prefer explicit values over None placeholders
    quote = {k: v for k, v in quote.items() if v is not None}

    info: Dict[str, Any] = {}
    try:
        raw_info = tk.info
        if isinstance(raw_info, dict):
            info = raw_info
    except Exception as exc:
        logging.warning(f"Yahoo fundamentals fetch failed for {clean_sym}: {exc}")
        info = {}

    def _roe_pct(raw: Any) -> Optional[float]:
        val = _safe_float(raw)
        if val is None:
            return None
        return round(val * 100.0, 2) if abs(val) <= 1.5 else round(val, 2)

    def _div_yield_pct(raw: Any) -> Optional[float]:
        val = _safe_float(raw)
        if val is None:
            return None
        return round(val, 2) if abs(val) <= 100.0 else None

    def _d2e_ratio(raw: Any) -> Optional[float]:
        val = _safe_float(raw)
        if val is None:
            return None
        # yfinance reports debtToEquity as a percentage (e.g. 44.3 => 0.44x)
        return round(val / 100.0, 3) if abs(val) > 5.0 else round(val, 3)

    fundamentals: Dict[str, Any] = {
        "company_name": info.get("longName") or info.get("shortName"),
        "sector": info.get("sector"),
        "market_cap": _safe_float(info.get("marketCap")),
        "pe_ratio": _safe_float(info.get("trailingPE")) or _safe_float(info.get("forwardPE")),
        "pb_ratio": _safe_float(info.get("priceToBook")),
        "industry_pe": None,
        "debt_to_equity": _d2e_ratio(info.get("debtToEquity")),
        "roe": _roe_pct(info.get("returnOnEquity")),
        "eps_ttm": _safe_float(info.get("trailingEps")),
        "dividend_yield": _div_yield_pct(info.get("dividendYield")),
    }
    any_fundamental = any(v is not None for k, v in fundamentals.items() if k not in ("industry_pe",))
    fundamentals["available"] = bool(any_fundamental)
    fundamentals["source"] = "yfinance_info" if any_fundamental else None
    for k in ("fiftyTwoWeekHigh", "fiftyTwoWeekLow"):
        val = _safe_float(info.get(k))
        if val is not None:
            out_key = "fifty_two_week_high" if k == "fiftyTwoWeekHigh" else "fifty_two_week_low"
            quote.setdefault(out_key, val)

    # Option-chain derived PCR and Max Pain (null when live OI is unavailable)
    pcr_ratio: Optional[float] = None
    max_pain_strike: Optional[float] = None
    try:
        exps = list(getattr(tk, "options", []) or [])
        if exps:
            chain = tk.option_chain(exps[0])
            cdf, pdf = chain.calls, chain.puts
            if cdf is not None and pdf is not None and not cdf.empty and not pdf.empty:
                merged = pd.merge(cdf, pdf, on="strike", suffixes=("_c", "_p"), how="inner")
                if not merged.empty:
                    call_oi = pd.to_numeric(merged.get("openInterest_c"), errors="coerce").fillna(0.0)
                    put_oi = pd.to_numeric(merged.get("openInterest_p"), errors="coerce").fillna(0.0)
                    tot_call = float(call_oi.sum())
                    tot_put = float(put_oi.sum())
                    if tot_call > 0 and tot_put > 0:
                        pcr_ratio = round(tot_put / tot_call, 3)
                    if tot_call + tot_put > 0:
                        from ml_service.options_math import compute_max_pain
                        strikes = pd.to_numeric(merged["strike"], errors="coerce").fillna(0.0).tolist()
                        max_pain_strike = round(float(compute_max_pain(strikes, call_oi.tolist(), put_oi.tolist())), 2)
    except Exception as exc:
        logging.info(f"Yahoo option chain unavailable for {clean_sym}: {exc}")

    return {
        "quote": quote,
        "closes": closes,
        "fundamentals": fundamentals,
        "pcr_ratio": pcr_ratio,
        "max_pain_strike": max_pain_strike,
    }


def _compute_rsi_status(rsi: Optional[float]) -> Optional[str]:
    if rsi is None:
        return None
    if rsi >= 70:
        return "OVERBOUGHT"
    if rsi <= 30:
        return "OVERSOLD"
    if rsi >= 55:
        return "BULLISH"
    if rsi <= 45:
        return "BEARISH"
    return "NEUTRAL"


def _compute_rsi_from_closes(closes: List[float]) -> Optional[float]:
    if not closes or len(closes) < 15:
        return None
    try:
        from ml_service.ai_audit_service import compute_rsi_14
        val = compute_rsi_14(np.asarray(closes, dtype=np.float64))
        return round(float(val), 2)
    except Exception:
        return None


async def _fetch_pg_last_candles(pg_pool, clean_sym: str) -> Optional[Dict[str, Any]]:
    if pg_pool is None:
        return None
    try:
        async with pg_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT date, open_price, high_price, low_price, close_price, volume
                FROM historical_stock_data
                WHERE symbol = $1 OR symbol = $2
                ORDER BY date DESC
                LIMIT 25
                """,
                clean_sym,
                f"{clean_sym}-EQ",
            )
        if not rows or len(rows) < 1:
            return None
        ordered = list(reversed(rows))
        last = ordered[-1]
        prev_close = float(ordered[-2]["close_price"]) if len(ordered) >= 2 else None
        return {
            "last_price": float(last["close_price"]),
            "prev_close": prev_close,
            "open": float(last["open_price"]),
            "high": float(last["high_price"]),
            "low": float(last["low_price"]),
            "volume": int(last["volume"] or 0),
            "date": str(last["date"]),
            "closes": [float(r["close_price"]) for r in ordered],
        }
    except Exception as exc:
        logging.info(f"PG candle lookup failed for overview {clean_sym}: {exc}")
        return None


@router.get("/overview/{symbol}", response_model=NseOverviewSchema)
async def get_nse_stock_overview(symbol: str, pg_pool=Depends(get_pg_pool)) -> NseOverviewSchema:
    """
    Live stock overview: OHLCV, previous close, circuit bands derived from prev close,
    fundamentals from Yahoo Finance (null when missing), PCR/Max Pain from the live option
    chain (null when unavailable), FII/DII flows (cached, explicit unavailable), and RSI.
    """
    clean_sym = _canonical_nse_symbol(symbol)
    cache_key = f"overview:{clean_sym}"
    cached = _cache_get(cache_key, 120.0)
    if cached is not None:
        return cached

    live_tick = _get_live_state_tick(clean_sym)
    yahoo_bundle: Optional[Dict[str, Any]] = None
    yahoo_error: Optional[str] = None
    bundle_key = f"yahoo_bundle:{clean_sym}"
    yahoo_bundle = _cache_get(bundle_key, 300.0)
    if yahoo_bundle is None:
        try:
            yahoo_bundle = await asyncio.wait_for(
                asyncio.to_thread(_fetch_yahoo_bundle_sync, clean_sym), timeout=20.0
            )
            _cache_set(bundle_key, yahoo_bundle)
        except Exception as exc:
            yahoo_error = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            yahoo_bundle = None

    quote: Dict[str, Any] = dict(yahoo_bundle.get("quote", {})) if yahoo_bundle else {}
    fundamentals = dict(yahoo_bundle.get("fundamentals", {})) if yahoo_bundle else {
        "company_name": None, "sector": None, "market_cap": None, "pe_ratio": None,
        "pb_ratio": None, "industry_pe": None, "debt_to_equity": None, "roe": None,
        "eps_ttm": None, "dividend_yield": None, "available": False, "source": None,
    }
    closes: List[float] = list(yahoo_bundle.get("closes", [])) if yahoo_bundle else []
    pcr_ratio = yahoo_bundle.get("pcr_ratio") if yahoo_bundle else None
    max_pain_strike = yahoo_bundle.get("max_pain_strike") if yahoo_bundle else None

    data_source = "yfinance"
    is_simulated = False
    reason = None
    if live_tick is not None:
        tick_is_simulated = bool(live_tick.get("is_simulated", False))
        has_real_yahoo_quote = bool(yahoo_bundle is not None and _safe_float(quote.get("last_price")) is not None)
        if not tick_is_simulated or not has_real_yahoo_quote:
            # Use the websocket tick only when it is real, or when no real quote exists
            # (in which case simulated ticks stay flagged via is_simulated=True).
            data_source = str(live_tick.get("data_source") or "ws_live_state")
            is_simulated = tick_is_simulated
            live_price = _safe_float(live_tick.get("price"))
            if live_price is not None and live_price > 0:
                quote["last_price"] = live_price
            for live_key, q_key in (
                ("prev_close", "prev_close"), ("open_price", "open"), ("day_high", "high"),
                ("day_low", "low"), ("volume_24h", "volume"),
                ("fifty_two_week_high", "fifty_two_week_high"), ("fifty_two_week_low", "fifty_two_week_low"),
            ):
                val = _safe_float(live_tick.get(live_key))
                if val is not None:
                    quote[q_key] = val
        if not fundamentals.get("company_name") and live_tick.get("company_name"):
            fundamentals["company_name"] = live_tick.get("company_name")

    # Historical fallback when live quote sources are unavailable
    if quote.get("last_price") is None:
        pg_data = await _fetch_pg_last_candles(pg_pool, clean_sym)
        if pg_data is not None and pg_data.get("last_price"):
            quote.update({k: pg_data[k] for k in ("last_price", "prev_close", "open", "high", "low", "volume") if pg_data.get(k) is not None})
            if not closes and pg_data.get("closes"):
                closes = pg_data["closes"]
            data_source = "postgres_daily_close"
        else:
            try:
                df_hist = await asyncio.to_thread(load_symbol_history_df_safe, clean_sym, 60)
            except Exception:
                df_hist = None
            if df_hist is not None and not df_hist.empty and "Close" in df_hist.columns:
                hist_closes = [float(x) for x in pd.to_numeric(df_hist["Close"], errors="coerce").dropna().tolist()]
                if hist_closes:
                    last_row = df_hist.iloc[-1]
                    quote.setdefault("last_price", hist_closes[-1])
                    if len(hist_closes) >= 2:
                        quote.setdefault("prev_close", hist_closes[-2])
                    quote.setdefault("open", _safe_float(last_row.get("Open")))
                    quote.setdefault("high", _safe_float(last_row.get("High")))
                    quote.setdefault("low", _safe_float(last_row.get("Low")))
                    quote.setdefault("volume", _safe_float(last_row.get("Volume")))
                    if not closes:
                        closes = hist_closes
                    data_source = "historical_daily_close"

    if quote.get("last_price") is None:
        if settings.DATA_STRICT_MODE:
            raise HTTPException(
                status_code=503,
                detail=f"Live market overview unavailable for {clean_sym} in DATA_STRICT_MODE ({yahoo_error or 'no live feed'}).",
            )
        data_source = "unavailable"
        reason = f"Live quote feed unavailable ({yahoo_error or 'no ticker or history source'})."

    if settings.DATA_STRICT_MODE and yahoo_bundle is None and (live_tick is None or is_simulated):
        raise HTTPException(
            status_code=503,
            detail=f"Live market overview unavailable for {clean_sym} in DATA_STRICT_MODE ({yahoo_error or 'no live feed'}).",
        )

    last_price = _safe_float(quote.get("last_price"))
    prev_close = _safe_float(quote.get("prev_close"))
    open_p = _safe_float(quote.get("open"))
    high_p = _safe_float(quote.get("high"))
    low_p = _safe_float(quote.get("low"))
    volume = _safe_int(quote.get("volume"))
    change = round(last_price - prev_close, 2) if (last_price is not None and prev_close not in (None, 0)) else None
    change_pct = round((change / prev_close) * 100.0, 2) if (change is not None and prev_close) else None

    band_pct = CIRCUIT_BAND_PCT_DEFAULT
    lower_circuit = round(prev_close * (1.0 - band_pct / 100.0), 2) if prev_close else None
    upper_circuit = round(prev_close * (1.0 + band_pct / 100.0), 2) if prev_close else None

    latest_rsi = _compute_rsi_from_closes(closes)
    rsi_status = _compute_rsi_status(latest_rsi)

    fii_dii_raw = await asyncio.to_thread(get_fii_dii_snapshot)
    fii_dii = NseFiiDiiSchema(**fii_dii_raw)

    schema = NseOverviewSchema(
        symbol=clean_sym,
        exchange="BSE" if clean_sym == "SENSEX" else "NSE",
        company_name=fundamentals.get("company_name") or quote.get("company_name"),
        last_price=last_price,
        prev_close=prev_close,
        open=round(open_p, 2) if open_p is not None else None,
        high=round(high_p, 2) if high_p is not None else None,
        low=round(low_p, 2) if low_p is not None else None,
        volume=volume,
        change=change,
        change_pct=change_pct,
        fifty_two_week_high=_safe_float(quote.get("fifty_two_week_high")),
        fifty_two_week_low=_safe_float(quote.get("fifty_two_week_low")),
        lower_circuit=lower_circuit,
        upper_circuit=upper_circuit,
        circuit_band_pct=band_pct if prev_close else None,
        pcr_ratio=pcr_ratio,
        max_pain_strike=max_pain_strike,
        latest_rsi=latest_rsi,
        rsi_status=rsi_status,
        fundamentals=NseOverviewFundamentalsSchema(**fundamentals),
        fii_dii=fii_dii,
        is_simulated=is_simulated,
        data_source=data_source,
        reason=reason,
        as_of=datetime.now(IST_OFFSET).isoformat(),
    )
    _cache_set(cache_key, schema)
    return schema


def load_symbol_history_df_safe(symbol: str, tail_bars: int = 60):
    try:
        from ml_service.ai_audit_service import load_symbol_history_df
        return load_symbol_history_df(symbol, tail_bars=tail_bars)
    except Exception:
        return None


# ---------------------------- Surveillance feeds ----------------------------

def _parse_fo_ban_csv(text: str) -> Dict[str, Any]:
    rows = list(csv.reader(io.StringIO(text)))
    ban_date: Optional[str] = None
    symbols: List[str] = []
    for row in rows:
        if not row:
            continue
        first = str(row[0]).strip()
        if not first:
            continue
        if ban_date is None:
            m = re.search(r"(\d{2}-[A-Za-z]{3}-\d{4})", first)
            if m:
                ban_date = m.group(1).upper()
        if first.isdigit() and len(row) >= 2:
            sym = str(row[1]).strip().upper()
            if sym and sym not in symbols:
                symbols.append(sym)
    return {"ban_date": ban_date, "symbols": symbols}


def _parse_stage_list_csv(text: str, framework: str) -> List[Dict[str, Any]]:
    rows = list(csv.reader(io.StringIO(text)))
    items: List[Dict[str, Any]] = []
    seen: set = set()
    section = ""
    for row in rows:
        if not row:
            continue
        cells = [str(c or "").strip() for c in row]
        first = cells[0]
        if not first:
            continue
        if first.lower() in ("long term", "short term"):
            section = first
            continue
        if not first.isdigit():
            continue
        if len(cells) < 5:
            continue
        symbol = cells[1].upper()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        name = cells[2] or None
        raw_stage = cells[4]
        cleaned = re.sub(r"\s*\(\d+\)\s*$", "", raw_stage).strip()
        if framework == "ASM":
            scope = "Short-term" if (cleaned.upper().startswith("STASM") or section.lower() == "short term") else "Long-term"
            numeral = cleaned.split("-")[-1].strip().upper() if "-" in cleaned else ""
            roman = {"I": "1", "II": "2", "III": "3", "IV": "4", "V": "5"}.get(numeral, "1")
            stage = f"ASM_STAGE_{roman}"
            label = f"{scope} ASM Stage {numeral or 'I'}"
        else:
            # NSE GSM stage values look like "GSM - 0 (99)", "GSM - VI (6)",
            # "IBC - Receipt & GSM 0 (62)" or "ESM I & GSM 0 (36)".
            m = re.search(r"GSM\s*-?\s*(?:STAGE\s*)?(\d+|[IVX]+)\b", cleaned, flags=re.IGNORECASE)
            raw_level = m.group(1).upper() if m else "0"
            roman_levels = {
                "0": "0", "I": "1", "II": "2", "III": "3", "IV": "4",
                "V": "5", "VI": "6", "VII": "7", "VIII": "8",
            }
            level = roman_levels.get(raw_level, raw_level if raw_level.isdigit() else "0")
            stage = f"GSM_STAGE_{level}"
            label = cleaned if cleaned else f"GSM Stage {level}"
        items.append({
            "symbol": symbol,
            "name": name,
            "framework": framework,
            "stage": stage,
            "stage_label": label,
            "detail": raw_stage,
        })
    items.sort(key=lambda x: x["symbol"])
    return items


def _http_get_text(url: str, timeout: int = 12) -> str:
    sess = requests.Session()
    try:
        sess.get("https://www.nseindia.com", headers=NSE_LIVE_HEADERS, timeout=6)
    except Exception:
        pass
    resp = sess.get(url, headers=NSE_LIVE_HEADERS, timeout=timeout)
    resp.raise_for_status()
    resp.encoding = resp.encoding or "utf-8"
    return resp.text


def _get_surveillance_sync() -> NseSurveillanceResponseSchema:
    cached = _cache_get("surveillance", 900.0)
    if cached is not None:
        return cached

    sources: Dict[str, str] = {}
    reasons: List[str] = []

    fo_ban_date: Optional[str] = None
    fo_ban: List[Dict[str, Any]] = []
    try:
        parsed = _parse_fo_ban_csv(_http_get_text(NSE_FO_BAN_URL))
        fo_ban_date = parsed["ban_date"]
        fo_ban = [
            {
                "symbol": sym,
                "name": None,
                "framework": "FNO_BAN",
                "stage": "FNO_BAN",
                "stage_label": "F&O Ban",
                "detail": f"Securities in ban for trade date {fo_ban_date}" if fo_ban_date else "Securities in F&O ban list",
            }
            for sym in parsed["symbols"]
        ]
        sources["fo_ban"] = "nse_fo_secban_live"
    except Exception as exc:
        sources["fo_ban"] = "unavailable"
        reasons.append(f"F&O ban list unavailable ({type(exc).__name__})")

    asm: List[Dict[str, Any]] = []
    try:
        asm = _parse_stage_list_csv(_http_get_text(NSE_ASM_URL), "ASM")
        sources["asm"] = "nse_reportASM_live"
    except Exception as exc:
        sources["asm"] = "unavailable"
        reasons.append(f"ASM list unavailable ({type(exc).__name__})")

    gsm: List[Dict[str, Any]] = []
    try:
        gsm = _parse_stage_list_csv(_http_get_text(NSE_GSM_URL), "GSM")
        sources["gsm"] = "nse_reportGSM_live"
    except Exception as exc:
        sources["gsm"] = "unavailable"
        reasons.append(f"GSM list unavailable ({type(exc).__name__})")

    feed_available = bool(asm or gsm or fo_ban) and any(v != "unavailable" for v in sources.values())
    payload = NseSurveillanceResponseSchema(
        as_of=datetime.now(IST_OFFSET).isoformat(),
        feed_available=feed_available,
        reason="; ".join(reasons) if reasons else None,
        sources=sources,
        fo_ban_date=fo_ban_date,
        asm=[SurveillanceItemSchema(**x) for x in asm],
        gsm=[SurveillanceItemSchema(**x) for x in gsm],
        fo_ban=[SurveillanceItemSchema(**x) for x in fo_ban],
        counts=SurveillanceCountsSchema(
            asm=len(asm), gsm=len(gsm), fo_ban=len(fo_ban), total=len(asm) + len(gsm) + len(fo_ban)
        ),
    )
    if feed_available:
        _cache_set("surveillance", payload)
    return payload


@router.get("/surveillance", response_model=NseSurveillanceResponseSchema)
async def get_nse_surveillance() -> NseSurveillanceResponseSchema:
    """Returns live NSE F&O ban, ASM and GSM surveillance lists with explicit feed status."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(_get_surveillance_sync), timeout=30.0)
    except Exception as exc:
        return NseSurveillanceResponseSchema(
            as_of=datetime.now(IST_OFFSET).isoformat(),
            feed_available=False,
            reason=f"NSE surveillance feeds unavailable ({type(exc).__name__})",
            sources={"fo_ban": "unavailable", "asm": "unavailable", "gsm": "unavailable"},
            fo_ban_date=None,
            asm=[],
            gsm=[],
            fo_ban=[],
            counts=SurveillanceCountsSchema(asm=0, gsm=0, fo_ban=0, total=0),
        )


