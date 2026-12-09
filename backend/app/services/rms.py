"""Pre-trade risk checks. Every rejection names the rule that fired."""

from __future__ import annotations

import math
import time
from typing import Any, Dict

from app.services.ledger import TradingLedger

OPS_LIMIT = 10
OPS_WINDOW_SECONDS = 1.0


class RiskRejection(Exception):
    def __init__(self, rule: str, message: str) -> None:
        super().__init__(message)
        self.rule = rule
        self.message = message


def increases_risk(ledger: TradingLedger, account_id: str, order: Dict[str, Any]) -> bool:
    """A buy, or a sell that opens/extends a short, increases exposure."""
    signed = ledger.position_qty(account_id, order["symbol"], order["product_type"], order.get("exchange", "NSE"))
    if order["side"] == "BUY":
        return signed >= 0
    return signed <= 0


def evaluate(ledger: TradingLedger, account: Dict[str, Any], order: Dict[str, Any], *, session_open: bool) -> None:
    risk = ledger.risk[account["id"]]
    if risk["trading_halted"]:
        raise RiskRejection("KILL_SWITCH", "Trading is halted for this account.")
    if not session_open and not order.get("amo"):
        raise RiskRejection("SESSION", "Cash market is closed. Mark the order AMO to queue it.")

    qty = float(order["qty"])
    if not math.isfinite(qty) or qty <= 0:
        raise RiskRejection("QTY", "Quantity must be a finite number greater than zero.")

    ltp = float(order["ltp"])
    if not math.isfinite(ltp) or ltp <= 0:
        raise RiskRejection("LTP", "A positive last traded price is required.")

    if order["order_type"] == "LIMIT":
        limit_price = float(order["limit_price"])
        if abs(limit_price - ltp) / ltp > 0.05:
            raise RiskRejection("PRICE_COLLAR", "Limit price is outside the 5% fat-finger collar around LTP.")
    else:
        spread = float(order.get("spread_pct") or 0.0)
        if spread > 0.015:
            raise RiskRejection("SPREAD", "Bid-ask spread is wider than 1.5%.")
        if order.get("l1_depth_empty"):
            raise RiskRejection("DEPTH", "Top-of-book depth is empty.")

    price = float(order["limit_price"] if order["order_type"] == "LIMIT" else ltp)
    notional = price * qty
    if notional > float(risk["max_order_notional"]):
        raise RiskRejection("NOTIONAL", "Order notional exceeds the account limit.")

    if order.get("segment") == "FO":
        lot = int(order.get("lot_size") or 1)
        if lot > 1 and int(qty) % lot != 0:
            raise RiskRejection("LOT", "Quantity is not a multiple of the contract lot size.")

    if order["product_type"] == "DELIVERY" and order["side"] == "SELL":
        held = ledger.position_qty(account["id"], order["symbol"], "DELIVERY", order.get("exchange", "NSE"))
        if held < qty:
            raise RiskRejection("CNC_SHORT", "Delivery sell exceeds long holdings. Naked CNC shorts are blocked.")

    leverage = 5.0 if order["product_type"] == "INTRADAY" else 1.0
    required_margin = notional / leverage
    if increases_risk(ledger, account["id"], order) and float(account["cash"]) < required_margin:
        raise RiskRejection("MARGIN", "Free cash is below the margin required for this order.")

    drawdown = float(account.get("intraday_drawdown_pct") or 0.0)
    limit = abs(float(risk["daily_drawdown_limit_pct"]))
    if drawdown <= -limit and increases_risk(ledger, account["id"], order):
        raise RiskRejection("DRAWDOWN", "Intraday drawdown limit is breached. New risk is blocked.")

    open_positions = sum(1 for key, row in ledger.positions.items() if key[0] == account["id"] and abs(row["qty"]) > 0)
    if increases_risk(ledger, account["id"], order) and open_positions >= int(risk["max_open_positions"]):
        already = ledger.position_qty(account["id"], order["symbol"], order["product_type"], order.get("exchange", "NSE"))
        if abs(already) == 0:
            raise RiskRejection("MAX_POSITIONS", "Open position cap is reached.")

    _consume_ops(ledger, account["id"])


def _consume_ops(ledger: TradingLedger, account_id: str) -> None:
    now = time.monotonic()
    window = ledger.ops.setdefault(account_id, [])
    window[:] = [stamp for stamp in window if now - stamp < OPS_WINDOW_SECONDS]
    if len(window) >= OPS_LIMIT:
        raise RiskRejection("OPS", "Order rate exceeds 10 orders per second.")
    window.append(now)
