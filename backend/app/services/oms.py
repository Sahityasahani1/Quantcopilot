"""Idempotent order state machine and paper-broker fills."""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, Optional

from app.services.charges import statutory_charges
from app.services.execution_adapters import ExecutionAdapter, PaperBrokerAdapter
from app.services.ledger import TradingLedger
from app.services.rms import RiskRejection, evaluate

TERMINAL = {"FILLED", "RISK_REJECTED", "BROKER_REJECTED", "CANCELLED"}
ALLOWED = {
    "CREATED": {"VALIDATED", "RISK_REJECTED", "CANCELLED"},
    "VALIDATED": {"RISK_APPROVED", "RISK_REJECTED", "CANCELLED"},
    "RISK_APPROVED": {"SUBMITTED", "CANCELLED"},
    "SUBMITTED": {"ACKED", "BROKER_REJECTED", "CANCELLED"},
    "ACKED": {"PARTIAL_FILL", "FILLED", "CANCELLED"},
    "PARTIAL_FILL": {"PARTIAL_FILL", "FILLED", "CANCELLED"},
    "FILLED": set(),
    "RISK_REJECTED": set(),
    "BROKER_REJECTED": set(),
    "CANCELLED": set(),
}

_SYMBOL_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 &-")


def assert_transition(current: str, nxt: str) -> None:
    if nxt not in ALLOWED.get(current, set()):
        raise ValueError(f"Illegal order transition {current} -> {nxt}")


def resolve_session_open() -> bool:
    """Live session check. Tests patch this so they do not depend on the wall clock."""
    from app.routers.nse_market import get_indian_market_status

    return bool(get_indian_market_status().is_market_open)


class OrderService:
    def __init__(self, ledger: TradingLedger, adapter: ExecutionAdapter | None = None) -> None:
        self.ledger = ledger
        self.adapter = adapter or PaperBrokerAdapter()

    def place_order(
        self,
        account: Dict[str, Any],
        payload: Dict[str, Any],
        *,
        actor_id: str,
        session_open: Optional[bool] = None,
        ip_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        client_order_id = str(payload["client_order_id"])
        existing = self.ledger.find_order_by_client_id(account["id"], client_order_id)
        if existing:
            return existing

        order = self._new_order(account["id"], payload)
        self.ledger.orders[order["id"]] = order
        self._move(order, "VALIDATED", actor_id, ip_address)

        if session_open is None:
            session_open = resolve_session_open()
        try:
            evaluate(self.ledger, account, order, session_open=session_open)
        except RiskRejection as rejection:
            order["rejection_rule"] = rejection.rule
            order["rejection_reason"] = rejection.message
            self._move(order, "RISK_REJECTED", actor_id, ip_address)
            self.ledger.append_audit(
                "ORDER_REJECTED",
                "order",
                order["id"],
                account["id"],
                actor_id,
                {"rule": rejection.rule, "reason": rejection.message},
                ip_address,
            )
            return order

        self._move(order, "RISK_APPROVED", actor_id, ip_address)
        self._move(order, "SUBMITTED", actor_id, ip_address)
        self._move(order, "ACKED", actor_id, ip_address)
        self._fill_paper(account, order, actor_id, ip_address)
        return order

    def cancel_open_orders(self, account_id: str, actor_id: str) -> int:
        cancelled = 0
        for order in self.ledger.orders.values():
            if order["account_id"] != account_id or order["status"] in TERMINAL:
                continue
            self._move(order, "CANCELLED", actor_id, None)
            cancelled += 1
        return cancelled

    def engage_kill_switch(self, account_id: str, actor_id: str) -> Dict[str, Any]:
        started = time.perf_counter()
        risk = self.ledger.risk[account_id]
        risk["trading_halted"] = True
        cancelled = self.cancel_open_orders(account_id, actor_id)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.ledger.append_audit(
            "KILL_SWITCH",
            "account",
            account_id,
            account_id,
            actor_id,
            {"cancelled": cancelled, "elapsed_ms": elapsed_ms},
        )
        return {"trading_halted": True, "cancelled_orders": cancelled, "elapsed_ms": elapsed_ms}

    def _new_order(self, account_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        symbol = str(payload["symbol"]).upper().strip()
        if not symbol or len(symbol) > 30 or any(ch not in _SYMBOL_OK for ch in symbol):
            raise ValueError("Symbol failed validation.")
        side = str(payload["side"]).upper()
        if side not in ("BUY", "SELL"):
            raise ValueError("Side must be BUY or SELL.")
        product = str(payload.get("product_type") or "INTRADAY").upper()
        if product not in ("INTRADAY", "DELIVERY", "OPTIONS_NRML"):
            raise ValueError("Unsupported product type.")
        order_type = str(payload.get("order_type") or "MARKET").upper()
        if order_type not in ("MARKET", "LIMIT"):
            raise ValueError("Unsupported order type.")
        if order_type == "LIMIT" and payload.get("limit_price") is None:
            raise ValueError("Limit price is required for LIMIT orders.")
        now = time.time()
        return {
            "id": str(uuid.uuid4()),
            "client_order_id": str(payload["client_order_id"]),
            "account_id": account_id,
            "symbol": symbol,
            "exchange": str(payload.get("exchange") or "NSE").upper(),
            "segment": str(payload.get("segment") or "EQ").upper(),
            "product_type": product,
            "side": side,
            "order_type": order_type,
            "qty": float(payload["qty"]),
            "filled_qty": 0.0,
            "limit_price": None if payload.get("limit_price") is None else float(payload["limit_price"]),
            "ltp": float(payload["ltp"]),
            "spread_pct": float(payload.get("spread_pct") or 0.0),
            "l1_depth_empty": bool(payload.get("l1_depth_empty") or False),
            "stop_loss_price": payload.get("stop_loss_price"),
            "target_price": payload.get("target_price"),
            "amo": bool(payload.get("amo") or False),
            "lot_size": int(payload.get("lot_size") or 1),
            "status": "CREATED",
            "algo_id": payload.get("algo_id"),
            "strategy_version": payload.get("strategy_version"),
            "signal_id": payload.get("signal_id"),
            "order_source": payload.get("order_source") or "API",
            "rejection_reason": None,
            "rejection_rule": None,
            "broker_order_id": None,
            "created_at": now,
            "updated_at": now,
        }

    def _move(self, order: Dict[str, Any], nxt: str, actor_id: str, ip_address: Optional[str]) -> None:
        assert_transition(order["status"], nxt)
        order["status"] = nxt
        order["updated_at"] = time.time()
        self.ledger.append_audit(
            "ORDER_STATE",
            "order",
            order["id"],
            order["account_id"],
            actor_id,
            {"status": nxt},
            ip_address,
        )

    def _fill_paper(self, account: Dict[str, Any], order: Dict[str, Any], actor_id: str, ip_address: Optional[str]) -> None:
        ack = self.adapter.submit(order)
        fill_price = float(ack["fill_price"])
        turnover = fill_price * float(order["qty"])
        fees = statutory_charges(order["product_type"], order["side"], turnover)
        self._apply_position(account, order, fill_price, fees["total"])
        execution = {
            "id": str(uuid.uuid4()),
            "order_id": order["id"],
            "account_id": account["id"],
            "symbol": order["symbol"],
            "fill_qty": float(order["qty"]),
            "fill_price": fill_price,
            **fees,
            "executed_at": time.time(),
        }
        self.ledger.executions.append(execution)
        order["filled_qty"] = float(order["qty"])
        order["broker_order_id"] = ack["broker_order_id"]
        self._move(order, "FILLED", actor_id, ip_address)


    def _apply_position(self, account: Dict[str, Any], order: Dict[str, Any], fill_price: float, fee_total: float) -> None:
        key = (account["id"], order["symbol"], order["exchange"], order["product_type"])
        pos = self.ledger.positions.get(key)
        if pos is None:
            pos = {"qty": 0.0, "avg_price": 0.0, "realized_pnl": 0.0}
            self.ledger.positions[key] = pos
        qty = float(order["qty"])
        signed = qty if order["side"] == "BUY" else -qty
        old = float(pos["qty"])
        new = old + signed
        if old == 0 or old * signed > 0:
            base = abs(old) * float(pos["avg_price"]) + qty * fill_price
            pos["avg_price"] = base / abs(new) if new != 0 else 0.0
        else:
            closed = min(abs(old), qty)
            direction = 1.0 if old > 0 else -1.0
            pos["realized_pnl"] = float(pos["realized_pnl"]) + closed * (fill_price - float(pos["avg_price"])) * direction
            if new == 0:
                pos["avg_price"] = 0.0
            elif old * new < 0:
                pos["avg_price"] = fill_price
        pos["qty"] = new
        pos["realized_pnl"] = float(pos["realized_pnl"]) - fee_total
        if order["side"] == "BUY":
            account["cash"] = float(account["cash"]) - (fill_price * qty) - fee_total
        else:
            account["cash"] = float(account["cash"]) + (fill_price * qty) - fee_total
