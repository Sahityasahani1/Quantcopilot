"""Phase 3 pre-trade RMS exit-gate tests: CNC shorts, fat-finger, margin, kill-switch, OPS."""

from __future__ import annotations

import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.services.ledger import TradingLedger, register_user
from app.services.oms import OrderService


def _principal(ledger: TradingLedger):
    created = register_user(ledger, "rms@example.com", "password123", role="TRADER")
    return created["user"], created["account"]


def _payload(**overrides):
    body = {
        "client_order_id": "client-rms-0001",
        "symbol": "INFY",
        "exchange": "NSE",
        "segment": "EQ",
        "product_type": "INTRADAY",
        "side": "BUY",
        "order_type": "MARKET",
        "qty": 10.0,
        "ltp": 1000.0,
    }
    body.update(overrides)
    return body


def test_cnc_naked_short_is_rejected():
    ledger = TradingLedger()
    user, account = _principal(ledger)
    order = OrderService(ledger).place_order(
        account,
        _payload(product_type="DELIVERY", side="SELL", qty=10.0),
        actor_id=user["id"],
        session_open=True,
    )
    assert order["status"] == "RISK_REJECTED"
    assert order["rejection_rule"] == "CNC_SHORT"


def test_fat_finger_price_collar_is_rejected():
    ledger = TradingLedger()
    user, account = _principal(ledger)
    order = OrderService(ledger).place_order(
        account,
        _payload(order_type="LIMIT", limit_price=1200.0, ltp=1000.0),
        actor_id=user["id"],
        session_open=True,
    )
    assert order["status"] == "RISK_REJECTED"
    assert order["rejection_rule"] == "PRICE_COLLAR"


def test_margin_breach_is_rejected():
    ledger = TradingLedger()
    user, account = _principal(ledger)
    account["cash"] = 1000.0  # 100k notional / 5x intraday leverage = 20k margin required
    order = OrderService(ledger).place_order(
        account,
        _payload(qty=100.0, ltp=1000.0),
        actor_id=user["id"],
        session_open=True,
    )
    assert order["status"] == "RISK_REJECTED"
    assert order["rejection_rule"] == "MARGIN"


def test_session_guard_and_amo_bypass():
    ledger = TradingLedger()
    user, account = _principal(ledger)
    service = OrderService(ledger)
    closed = service.place_order(
        account, _payload(client_order_id="client-rms-closed"), actor_id=user["id"], session_open=False
    )
    assert closed["rejection_rule"] == "SESSION"
    amo = service.place_order(
        account,
        _payload(client_order_id="client-rms-amo", amo=True),
        actor_id=user["id"],
        session_open=False,
    )
    assert amo["status"] == "FILLED"


def test_kill_switch_halts_orders_under_100ms():
    ledger = TradingLedger()
    user, account = _principal(ledger)
    service = OrderService(ledger)
    service.place_order(account, _payload(client_order_id="client-rms-pre"), actor_id=user["id"], session_open=True)

    result = service.engage_kill_switch(account["id"], user["id"])
    assert result["trading_halted"] is True
    assert result["elapsed_ms"] < 100.0

    blocked = service.place_order(
        account, _payload(client_order_id="client-rms-post"), actor_id=user["id"], session_open=True
    )
    assert blocked["status"] == "RISK_REJECTED"
    assert blocked["rejection_rule"] == "KILL_SWITCH"


def test_ops_rate_limit_blocks_eleventh_order():
    ledger = TradingLedger()
    user, account = _principal(ledger)
    service = OrderService(ledger)
    statuses = []
    for i in range(11):
        order = service.place_order(
            account,
            _payload(client_order_id=f"client-ops-{i:04d}", qty=1.0),
            actor_id=user["id"],
            session_open=True,
        )
        statuses.append(order["rejection_rule"])
    assert statuses[:10] == [None] * 10
    assert statuses[10] == "OPS"
