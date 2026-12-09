"""Phase 3 OMS exit-gate tests: idempotency, state machine, and execution ledger integrity."""

from __future__ import annotations

import os
import sys

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.services.charges import statutory_charges
from app.services.execution_adapters import (
    BrokerNotConfigured,
    LiveTradingDisabled,
    PaperBrokerAdapter,
    build_adapter,
)
from app.services.ledger import TradingLedger, register_user
from app.services.oms import OrderService, assert_transition


def _principal(ledger: TradingLedger, email: str = "oms@example.com"):
    created = register_user(ledger, email, "password123", role="TRADER")
    return created["user"], created["account"]


def _payload(**overrides):
    body = {
        "client_order_id": "client-oms-0001",
        "symbol": "RELIANCE",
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


def test_duplicate_client_order_id_returns_original_without_double_fill():
    ledger = TradingLedger()
    user, account = _principal(ledger)
    service = OrderService(ledger)

    first = service.place_order(account, _payload(), actor_id=user["id"], session_open=True)
    second = service.place_order(account, _payload(), actor_id=user["id"], session_open=True)

    assert first["id"] == second["id"]
    assert first["status"] == "FILLED"
    assert len(ledger.orders) == 1
    assert len(ledger.executions) == 1
    assert ledger.position_qty(account["id"], "RELIANCE", "INTRADAY") == pytest.approx(10.0)


def test_order_state_machine_enforces_legal_transitions():
    assert_transition("CREATED", "VALIDATED")
    assert_transition("VALIDATED", "RISK_APPROVED")
    assert_transition("ACKED", "FILLED")
    for bad in [("FILLED", "SUBMITTED"), ("CREATED", "FILLED"), ("RISK_REJECTED", "VALIDATED")]:
        with pytest.raises(ValueError):
            assert_transition(*bad)


def test_execution_ledger_matches_position_cash_and_realized_pnl():
    ledger = TradingLedger()
    user, account = _principal(ledger, "ledger@example.com")
    service = OrderService(ledger)
    start_cash = float(account["cash"])

    buy = service.place_order(
        account, _payload(client_order_id="client-buy-0001", qty=10.0, ltp=1000.0),
        actor_id=user["id"], session_open=True,
    )
    sell = service.place_order(
        account, _payload(client_order_id="client-sell-0001", side="SELL", qty=10.0, ltp=1100.0),
        actor_id=user["id"], session_open=True,
    )
    assert buy["status"] == "FILLED" and sell["status"] == "FILLED"

    fee_buy = statutory_charges("INTRADAY", "BUY", 1000.0 * 10.0)["total"]
    fee_sell = statutory_charges("INTRADAY", "SELL", 1100.0 * 10.0)["total"]
    expected_cash = start_cash - 1000.0 * 10.0 - fee_buy + 1100.0 * 10.0 - fee_sell
    expected_realized = 10.0 * (1100.0 - 1000.0) - fee_buy - fee_sell

    key = (account["id"], "RELIANCE", "NSE", "INTRADAY")
    pos = ledger.positions[key]
    assert pos["qty"] == pytest.approx(0.0)
    assert pos["realized_pnl"] == pytest.approx(expected_realized, rel=1e-9, abs=1e-6)
    assert float(account["cash"]) == pytest.approx(expected_cash, rel=1e-9, abs=1e-6)

    # Executions sum to the filled quantities and their fees reconcile to the ledger.
    assert len(ledger.executions) == 2
    assert sum(e["fill_qty"] for e in ledger.executions) == pytest.approx(20.0)
    assert sum(e["total"] for e in ledger.executions) == pytest.approx(fee_buy + fee_sell, rel=1e-9)


def test_paper_adapter_applies_half_spread_and_slippage():
    adapter = PaperBrokerAdapter(slippage_bps=10.0)
    buy = adapter.submit(
        {"order_type": "MARKET", "ltp": 1000.0, "limit_price": None, "spread_pct": 0.02, "side": "BUY", "qty": 5.0}
    )
    sell = adapter.submit(
        {"order_type": "MARKET", "ltp": 1000.0, "limit_price": None, "spread_pct": 0.02, "side": "SELL", "qty": 5.0}
    )
    assert buy["status"] == "FILLED" and buy["broker_order_id"].startswith("PAPER-")
    assert buy["fill_price"] == pytest.approx(1011.0)
    assert sell["fill_price"] == pytest.approx(989.0)


def test_live_adapters_are_fail_closed():
    for broker in ("KITE", "DHAN"):
        with pytest.raises(BrokerNotConfigured):
            build_adapter(broker)
    kite = build_adapter("KITE", api_key="k", api_secret="s", access_token="t")
    with pytest.raises(LiveTradingDisabled):
        kite.submit({"order_type": "MARKET", "ltp": 100.0, "side": "BUY", "qty": 1.0})
    assert kite.reconcile_open_orders(TradingLedger(), "acct") == []
