"""NSE Intraday (MIS) 15:15 IST auto-square-off worker (Phase 3 P3-04)."""

from __future__ import annotations

import uuid
from datetime import datetime, time as dt_time
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from app.services.ledger import TradingLedger
from app.services.nse_calendar import NSEHolidayCalendar
from app.services.oms import OrderService

IST = ZoneInfo("Asia/Kolkata")
MIS_SQUAREOFF_TIME = dt_time(15, 15)


def should_squareoff_mis(now_ist: Optional[datetime] = None) -> bool:
    """Return True on NSE trading days at or after 15:15 IST."""
    current = now_ist or datetime.now(IST)
    if not NSEHolidayCalendar().is_trading_day(current.date()):
        return False
    return current.timetz().replace(tzinfo=None) >= MIS_SQUAREOFF_TIME


def run_mis_squareoff(
    ledger: TradingLedger,
    *,
    price_lookup: Optional[Callable[[str, str], Optional[float]]] = None,
    now_ist: Optional[datetime] = None,
    force: bool = False,
) -> List[Dict[str, Any]]:
    """Flatten every open INTRADAY position after 15:15 IST via the OMS."""
    current = now_ist or datetime.now(IST)
    if not force and not should_squareoff_mis(current):
        return []

    service = OrderService(ledger)
    closed_orders: List[Dict[str, Any]] = []
    stamp = current.strftime("%Y%m%d")

    for (account_id, symbol, exchange, product_type), pos in list(ledger.positions.items()):
        if product_type != "INTRADAY":
            continue
        qty = float(pos.get("qty") or 0.0)
        if abs(qty) <= 1e-9:
            continue
        account = ledger.accounts.get(account_id)
        if account is None:
            continue

        ltp = price_lookup(symbol, exchange) if price_lookup else None
        if not ltp or ltp <= 0:
            ltp = float(pos.get("avg_price") or 0.0)
        if ltp <= 0:
            continue

        side = "SELL" if qty > 0 else "BUY"
        order = service.place_order(
            account,
            {
                "client_order_id": f"mis-sqoff-{stamp}-{uuid.uuid4().hex[:12]}",
                "symbol": symbol,
                "exchange": exchange,
                "segment": "EQ",
                "product_type": "INTRADAY",
                "side": side,
                "order_type": "MARKET",
                "qty": abs(qty),
                "ltp": ltp,
                "algo_id": "mis_auto_squareoff",
                "strategy_version": "p3_rms_1515",
                "order_source": "MIS_SQUAREOFF",
            },
            actor_id=account["user_id"],
            session_open=True,
        )
        closed_orders.append(order)

    return closed_orders
