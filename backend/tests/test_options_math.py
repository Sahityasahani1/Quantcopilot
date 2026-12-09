"""Phase 2 Options Math, Official NSE Calendar & Expiry Exit-Gate Tests."""

import math
from datetime import date, datetime, timezone, timedelta
import os
import sys

import numpy as np
import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.services.nse_calendar import IST_OFFSET, NSEHolidayCalendar
from ml_service.options_math import (
    compute_gex_profile,
    compute_max_pain,
    implied_volatility,
    price_and_greeks,
)


def test_put_call_parity_black_scholes_and_black76():
    S = 24500.0
    strikes = np.array([23500.0, 24000.0, 24500.0, 25000.0, 25500.0])
    T = 21.0 / 365.0
    r = 0.065
    q = 0.012
    sigma = 0.165

    # Equity Black-Scholes: C - P = S * exp(-qT) - K * exp(-rT)
    c_bs = price_and_greeks(S, strikes, T, r, q, sigma, "CE", is_futures=False)
    p_bs = price_and_greeks(S, strikes, T, r, q, sigma, "PE", is_futures=False)
    lhs = c_bs["price"] - p_bs["price"]
    rhs = S * math.exp(-q * T) - strikes * math.exp(-r * T)
    assert np.max(np.abs(lhs - rhs)) < 1e-6

    # Equal gamma and vega between calls and puts at the same strike
    assert np.max(np.abs(c_bs["gamma"] - p_bs["gamma"])) < 1e-9
    assert np.max(np.abs(c_bs["vega"] - p_bs["vega"])) < 1e-9

    # Index Black-76: C - P = exp(-rT) * (F - K) where F = S * exp((r - q) * T)
    c_b76 = price_and_greeks(S, strikes, T, r, q, sigma, "CE", is_futures=True)
    p_b76 = price_and_greeks(S, strikes, T, r, q, sigma, "PE", is_futures=True)
    lhs76 = c_b76["price"] - p_b76["price"]
    F_fwd = S * math.exp((r - q) * T)
    rhs76 = math.exp(-r * T) * (F_fwd - strikes)
    assert np.max(np.abs(lhs76 - rhs76)) < 1e-6


@pytest.mark.parametrize("sigma_true", [0.11, 0.22, 0.48])
@pytest.mark.parametrize("K", [23200.0, 24500.0, 25800.0])
@pytest.mark.parametrize("opt_type", ["CE", "PE"])
def test_implied_volatility_brent_recovery(sigma_true, K, opt_type):
    S = 24500.0
    T = 18.0 / 365.0
    r = 0.065
    res = price_and_greeks(S, K, T, r, 0.0, sigma_true, opt_type, is_futures=False)
    ltp = float(res["price"][0])
    iv_rec = implied_volatility(ltp, S, K, T, r, 0.0, opt_type, is_futures=False)
    assert iv_rec is not None
    assert abs(iv_rec - sigma_true) < 1e-5


def test_max_pain_and_gex_exact():
    strikes = [24000.0, 24200.0, 24400.0, 24600.0, 24800.0]
    # Heavy short call wall & put wall concentrated at 24400 -> Max Pain == 24400
    call_oi = [5000, 10000, 150000, 120000, 180000]
    put_oi = [160000, 130000, 140000, 10000, 5000]
    mp = compute_max_pain(strikes, call_oi, put_oi)
    assert mp == 24400.0

    gammas = [0.0004, 0.0008, 0.0012, 0.0008, 0.0004]
    gex = compute_gex_profile(
        spot=24450.0,
        strikes=strikes,
        call_gammas=gammas,
        put_gammas=gammas,
        call_oi=call_oi,
        put_oi=put_oi,
        lot_size=25,
    )
    assert "net_gex" in gex and "gex_flip_strike" in gex
    assert len(gex["per_strike_gex"]) == len(strikes)


def test_nse_holiday_calendar_and_expiries():
    cal = NSEHolidayCalendar()
    # Republic Day 2026-01-26 is a Monday -> MUST NOT be reported OPEN
    rep_day_noon = datetime(2026, 1, 26, 11, 30, 0, tzinfo=IST_OFFSET)
    st = cal.get_session_status(rep_day_noon)
    assert st["is_market_open"] is False
    assert st["status"] == "HOLIDAY"

    # Normal Wednesday trading hours -> OPEN
    wed_noon = datetime(2026, 1, 28, 11, 30, 0, tzinfo=IST_OFFSET)
    st_open = cal.get_session_status(wed_noon)
    assert st_open["is_market_open"] is True
    assert st_open["status"] == "OPEN"

    # Expiries never land on holidays or weekends
    exps = cal.get_upcoming_expiries("NIFTY 50", as_of_date=date(2026, 3, 20), count=4)
    assert len(exps) == 4
    for e in exps:
        ed = datetime.strptime(e["iso_date"], "%Y-%m-%d").date()
        assert cal.is_trading_day(ed)
