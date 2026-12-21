"""Utilities for normalizing broker instrument masters and safe WS sharding.

The broker-specific download/authentication is deliberately supplied by the deployment;
this module accepts the downloaded Kite/Dhan CSV rows and keeps the decoder maps aligned.
"""

from __future__ import annotations

import csv
import io
import os
from datetime import date
from typing import Any, Dict, Iterable, Iterator, List, Sequence

MAX_TOKENS_PER_SOCKET = 2500


def parse_instrument_csv(content: str) -> List[Dict[str, Any]]:
    """Parse common Kite/Dhan instrument CSV columns into normalized records."""
    rows: List[Dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(content)):
        token = row.get("instrument_token") or row.get("security_id") or row.get("token")
        symbol = row.get("tradingsymbol") or row.get("trading_symbol") or row.get("symbol")
        if not token or not symbol:
            continue
        rows.append({
            "token": str(token),
            "symbol": str(symbol).strip().upper(),
            "exchange": str(row.get("exchange") or row.get("exchange_segment") or "NSE").upper(),
            "name": str(row.get("name") or "").strip(),
            "isin": str(row.get("isin") or "").strip(),
            "instrument_type": str(row.get("instrument_type") or row.get("instrument") or "").upper(),
            "expiry": row.get("expiry") or None,
            "strike": _number(row.get("strike")),
            "lot_size": _integer(row.get("lot_size")),
            "tick_size": _number(row.get("tick_size")),
        })
    return rows


def shard_tokens(tokens: Iterable[Any], limit: int = MAX_TOKENS_PER_SOCKET) -> List[List[Any]]:
    if limit < 1:
        raise ValueError("limit must be positive")
    unique = list(dict.fromkeys(tokens))
    return [unique[i:i + limit] for i in range(0, len(unique), limit)]


def decoder_maps(rows: Sequence[Dict[str, Any]]) -> tuple[Dict[int, str], Dict[int, str]]:
    """Return token->symbol maps usable by Kite and Dhan decoders."""
    mapping: Dict[int, str] = {}
    for row in rows:
        try:
            mapping[int(row["token"])] = str(row["symbol"])
        except (KeyError, TypeError, ValueError):
            continue
    return mapping, mapping.copy()


def fetch_kite_instruments(api_key: str, access_token: str, timeout: int = 20) -> List[Dict[str, Any]]:
    """Download Kite's daily instrument master and normalize it."""
    import requests

    response = requests.get(
        "https://api.kite.trade/instruments",
        headers={"X-Kite-Version": "3", "Authorization": f"token {api_key}:{access_token}"},
        timeout=timeout,
    )
    response.raise_for_status()
    rows = parse_instrument_csv(response.text)
    if not rows:
        raise ValueError("Kite instrument master was empty")
    return rows


def select_kite_subscription_rows(rows: Sequence[Dict[str, Any]], spot_prices: Dict[str, float]) -> List[Dict[str, Any]]:
    """Select NSE/BSE cash, indices, futures, and spot ±10 options for two expiries."""
    cash = [r for r in rows if r["exchange"] in {"NSE", "BSE"} and r["instrument_type"] in {"EQ", "INDEX"}]
    futures = [r for r in rows if r["exchange"] in {"NFO", "BFO"} and r["instrument_type"] in {"FUT", "FUTSTK", "FUTIDX"}]
    options_by_underlying: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        if row["exchange"] not in {"NFO", "BFO"} or row["instrument_type"] not in {"CE", "PE"}:
            continue
        underlying = row.get("name", "").strip().upper()
        if underlying:
            options_by_underlying.setdefault(underlying, []).append(row)
    options: List[Dict[str, Any]] = []
    for underlying, contracts in options_by_underlying.items():
        spot = spot_prices.get(underlying)
        if not spot:
            continue
        expiries = sorted({str(r["expiry"]) for r in contracts if r.get("expiry") and str(r["expiry"]) >= date.today().isoformat()})[:2]
        contracts = [r for r in contracts if str(r.get("expiry")) in expiries]
        strikes = sorted({float(r["strike"]) for r in contracts if r.get("strike") is not None})
        near = sorted(strikes, key=lambda strike: abs(strike - float(spot)))[:21]
        for row in contracts:
            if row.get("strike") is not None and float(row["strike"]) in near:
                row = dict(row)
                display_underlying = "NIFTY 50" if underlying == "NIFTY" else underlying
                row["contract_symbol"] = f"{display_underlying} {float(row['strike']):g} {row['instrument_type']}"
                options.append(row)
    selected: Dict[str, Dict[str, Any]] = {}
    for row in cash + futures + options:
        selected[row["token"]] = row
    return list(selected.values())


def _number(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _integer(value: Any) -> int | None:
    try:
        return int(float(value)) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None
