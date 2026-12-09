"""
QuantCopilot AI - Vectorized Black-Scholes / Black-76 Option Pricing, Brent IV & GEX (Phase 2: P2-03)

Replaces linear Delta / Gaussian Gamma / random OI heuristics in fno.py with exact
analytical European Greeks, Brent/Newton-Raphson Implied Volatility root-finding,
aggregate buyer payout Max Pain, and Dealer Gamma Exposure (GEX).
"""

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple
import numpy as np
from scipy import optimize, stats


SQRT_2PI = math.sqrt(2.0 * math.pi)


def _norm_pdf(x: np.ndarray) -> np.ndarray:
    return np.exp(-0.5 * (x ** 2)) / SQRT_2PI


def _bs_d1_d2(
    S: np.ndarray,
    K: np.ndarray,
    T: np.ndarray,
    r: float,
    q: float,
    sigma: np.ndarray,
    is_futures: bool = False,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Computes (F_or_S, d1, d2) safely vectorized for Black-Scholes-Merton or Black-76."""
    t_safe = np.maximum(np.asarray(T, dtype=np.float64), 1e-6)
    s_safe = np.maximum(np.asarray(S, dtype=np.float64), 1e-6)
    k_safe = np.maximum(np.asarray(K, dtype=np.float64), 1e-6)
    sig_safe = np.maximum(np.asarray(sigma, dtype=np.float64), 1e-5)

    vol_sqrt_t = sig_safe * np.sqrt(t_safe)
    if is_futures:
        # Black-76: inputs treated directly as futures/forward price F when S is already F
        # OR forward F = S * exp((r-q)*T) when spot S is given; use F = S directly if q == 0 in index parity
        F = s_safe * np.exp((r - q) * t_safe)
        d1 = (np.log(F / k_safe) + 0.5 * (sig_safe ** 2) * t_safe) / vol_sqrt_t
        d2 = d1 - vol_sqrt_t
        return F, d1, d2

    d1 = (np.log(s_safe / k_safe) + (r - q + 0.5 * (sig_safe ** 2)) * t_safe) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t
    return s_safe, d1, d2


def price_and_greeks(
    S: Any,
    K: Any,
    T: Any,
    r: float,
    q: float,
    sigma: Any,
    option_type: str = "CE",
    is_futures: bool = False,
) -> Dict[str, np.ndarray]:
    """
    Vectorized Black-Scholes-Merton (is_futures=False) or Black-76 (is_futures=True) pricing & Greeks.
    Returns price, delta, gamma, theta (per calendar day), vega (per 1% IV), rho (per 1% rate), vanna, volga.
    """
    s_arr = np.broadcast_to(np.asarray(S, dtype=np.float64), np.broadcast_shapes(np.shape(S), np.shape(K), np.shape(T), np.shape(sigma))).copy()
    k_arr = np.broadcast_to(np.asarray(K, dtype=np.float64), s_arr.shape).copy()
    t_arr = np.maximum(np.broadcast_to(np.asarray(T, dtype=np.float64), s_arr.shape), 1e-6)
    sig_arr = np.maximum(np.broadcast_to(np.asarray(sigma, dtype=np.float64), s_arr.shape), 1e-5)

    is_call = option_type.strip().upper() in ("C", "CE", "CALL")
    base_p, d1, d2 = _bs_d1_d2(s_arr, k_arr, t_arr, r, q, sig_arr, is_futures=is_futures)

    disc_r = np.exp(-r * t_arr)
    disc_q = disc_r if is_futures else np.exp(-q * t_arr)
    sqrt_t = np.sqrt(t_arr)
    n_d1 = _norm_pdf(d1)

    if is_call:
        nd1 = stats.norm.cdf(d1)
        nd2 = stats.norm.cdf(d2)
        price = base_p * disc_q * nd1 - k_arr * disc_r * nd2
        delta = disc_q * nd1
        rho_raw = k_arr * t_arr * disc_r * nd2 if not is_futures else -t_arr * price
        if is_futures:
            theta_annual = -base_p * disc_r * n_d1 * sig_arr / (2.0 * sqrt_t) + r * (base_p * disc_r * nd1 - k_arr * disc_r * nd2)
        else:
            theta_annual = (
                -(base_p * disc_q * n_d1 * sig_arr) / (2.0 * sqrt_t)
                - r * k_arr * disc_r * nd2
                + q * base_p * disc_q * nd1
            )
    else:
        n_md1 = stats.norm.cdf(-d1)
        n_md2 = stats.norm.cdf(-d2)
        price = k_arr * disc_r * n_md2 - base_p * disc_q * n_md1
        delta = disc_q * (stats.norm.cdf(d1) - 1.0)
        rho_raw = -k_arr * t_arr * disc_r * n_md2 if not is_futures else -t_arr * price
        if is_futures:
            theta_annual = -base_p * disc_r * n_d1 * sig_arr / (2.0 * sqrt_t) + r * (k_arr * disc_r * n_md2 - base_p * disc_r * n_md1)
        else:
            theta_annual = (
                -(base_p * disc_q * n_d1 * sig_arr) / (2.0 * sqrt_t)
                + r * k_arr * disc_r * n_md2
                - q * base_p * disc_q * n_md1
            )

    gamma = (disc_q * n_d1) / np.maximum(base_p * sig_arr * sqrt_t, 1e-12)
    vega_raw = base_p * disc_q * n_d1 * sqrt_t
    vanna = -disc_q * n_d1 * (d2 / np.maximum(sig_arr, 1e-6))
    volga = vega_raw * ((d1 * d2) / np.maximum(sig_arr, 1e-6))

    return {
        "price": np.atleast_1d(np.maximum(0.0, price)),
        "delta": np.atleast_1d(delta),
        "gamma": np.atleast_1d(gamma),
        "theta": np.atleast_1d(theta_annual / 365.0),
        "vega": np.atleast_1d(vega_raw * 0.01),
        "rho": np.atleast_1d(rho_raw * 0.01),
        "vanna": np.atleast_1d(vanna * 0.01),
        "volga": np.atleast_1d(volga * 0.01),
    }


def implied_volatility(
    market_ltp: float,
    S: float,
    K: float,
    T: float,
    r: float = 0.065,
    q: float = 0.0,
    option_type: str = "CE",
    is_futures: bool = False,
) -> Optional[float]:
    """
    Solves European Implied Volatility via fast Newton-Raphson warm-start falling back
    to robust Brent bracketing [1e-4, 5.0] after strict no-arbitrage bounds checks.
    """
    ltp = float(market_ltp)
    if ltp <= 0.0 or S <= 0.0 or K <= 0.0 or T <= 0.0:
        return None

    t_safe = max(float(T), 1e-6)
    disc_r = math.exp(-r * t_safe)
    disc_q = disc_r if is_futures else math.exp(-q * t_safe)
    base_p = S * math.exp((r - q) * t_safe) if is_futures else S
    is_call = option_type.strip().upper() in ("C", "CE", "CALL")

    intrinsic = max(0.0, base_p * disc_q - K * disc_r) if is_call else max(0.0, K * disc_r - base_p * disc_q)
    upper = base_p * disc_q if is_call else K * disc_r

    if ltp < intrinsic - 1e-5 or ltp >= upper:
        return None
    if abs(ltp - intrinsic) <= 1e-6:
        return 1e-4

    # Try 5 Newton-Raphson steps first using Brenner-Subrahmanyam ATM seed
    sigma = max(0.05, min(2.0, math.sqrt(2.0 * math.pi / t_safe) * (ltp / max(S, 1.0))))
    for _ in range(5):
        res = price_and_greeks(S, K, t_safe, r, q, sigma, option_type=option_type, is_futures=is_futures)
        diff = float(res["price"][0]) - ltp
        if abs(diff) < 1e-6:
            return float(sigma)
        vega_unit = float(res["vega"][0]) * 100.0
        if vega_unit < 1e-7:
            break
        nxt = sigma - diff / vega_unit
        if nxt <= 1e-4 or nxt >= 5.0:
            break
        sigma = nxt

    def _obj(vol: float) -> float:
        p = float(price_and_greeks(S, K, t_safe, r, q, vol, option_type=option_type, is_futures=is_futures)["price"][0])
        return p - ltp

    try:
        f_lo = _obj(1e-4)
        f_hi = _obj(5.0)
        if f_lo * f_hi > 0:
            return None
        return float(optimize.brentq(_obj, 1e-4, 5.0, xtol=1e-7, maxiter=80))
    except Exception:
        return None


def compute_max_pain(strikes: Sequence[float], call_oi: Sequence[float], put_oi: Sequence[float]) -> float:
    """Finds exact expiry price minimizing aggregate option buyer intrinsic payout."""
    k_arr = np.asarray(strikes, dtype=np.float64)
    c_arr = np.asarray(call_oi, dtype=np.float64)
    p_arr = np.asarray(put_oi, dtype=np.float64)
    if len(k_arr) == 0:
        return 0.0

    # Matrix subtraction: payout[i, j] evaluated at settlement strike k_arr[i] across contracts k_arr[j]
    settle = k_arr[:, np.newaxis]
    contr = k_arr[np.newaxis, :]
    call_payout = np.maximum(0.0, settle - contr) * c_arr[np.newaxis, :]
    put_payout = np.maximum(0.0, contr - settle) * p_arr[np.newaxis, :]
    total_pain = np.sum(call_payout + put_payout, axis=1)
    return float(k_arr[int(np.argmin(total_pain))])


def compute_gex_profile(
    spot: float,
    strikes: Sequence[float],
    call_gammas: Sequence[float],
    put_gammas: Optional[Sequence[float]],
    call_oi: Sequence[float],
    put_oi: Sequence[float],
    lot_size: int = 25,
) -> Dict[str, Any]:
    """
    Computes Dealer Gamma Exposure (GEX) per strike (INR sensitivity for a 1% spot move):
      GEX(K) = (Call_Gamma(K) * Call_OI(K) - Put_Gamma(K) * Put_OI(K)) * Lot_Size * Spot^2 * 0.01
    Detects gamma flip point and POSITIVE vs NEGATIVE dealer gamma regime.
    """
    k_arr = np.asarray(strikes, dtype=np.float64)
    cg_arr = np.asarray(call_gammas, dtype=np.float64)
    pg_arr = np.asarray(put_gammas, dtype=np.float64) if put_gammas is not None else cg_arr
    c_arr = np.asarray(call_oi, dtype=np.float64)
    p_arr = np.asarray(put_oi, dtype=np.float64)
    if len(k_arr) == 0 or spot <= 0:
        return {
            "net_gex": 0.0,
            "net_gex_cr": 0.0,
            "gamma_regime": "NEUTRAL",
            "gex_flip_strike": None,
            "zero_gamma_level": None,
            "per_strike_gex": [],
            "per_strike": [],
        }

    gex_inr = (cg_arr * c_arr - pg_arr * p_arr) * float(lot_size) * (float(spot) ** 2) * 0.01
    net_gex_inr = float(np.sum(gex_inr))
    net_gex_cr = float(net_gex_inr / 1e7)

    order = np.argsort(k_arr)
    ks = k_arr[order]
    gs = gex_inr[order]
    zero_level: Optional[float] = None
    best_dist = float("inf")
    for idx in range(len(ks) - 1):
        if gs[idx] * gs[idx + 1] < 0:
            frac = abs(gs[idx]) / max(1e-12, abs(gs[idx]) + abs(gs[idx + 1]))
            cross = float(ks[idx] + frac * (ks[idx + 1] - ks[idx]))
            if abs(cross - spot) < best_dist:
                best_dist = abs(cross - spot)
                zero_level = round(cross, 2)

    regime = "POSITIVE_GAMMA_STABILIZING" if net_gex_cr >= 0 else "NEGATIVE_GAMMA_VOLATILE"
    per_strike_list = [
        {"strike": float(k_arr[i]), "gex_inr": round(float(gex_inr[i]), 2), "gex_cr": round(float(gex_inr[i] / 1e7), 4)}
        for i in range(len(k_arr))
    ]
    return {
        "net_gex": round(net_gex_inr, 2),
        "net_gex_cr": round(net_gex_cr, 3),
        "gamma_regime": regime,
        "gex_flip_strike": zero_level,
        "zero_gamma_level": zero_level,
        "per_strike_gex": per_strike_list,
        "per_strike": per_strike_list,
    }
