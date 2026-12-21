"""End-to-end tests for multi-week live shadow-trading vs. backtest parity gate."""

from __future__ import annotations

import os
import sys

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(REPO_ROOT, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.services.execution_adapters import LiveTradingDisabled, PaperBrokerAdapter, build_adapter  # noqa: E402
from app.services.ledger import TradingLedger, register_user  # noqa: E402
from app.services.oms import OrderService  # noqa: E402
from app.services.shadow_runner import ShadowParityService  # noqa: E402


def test_shadow_parity_25_day_paper_loop_and_promotion_gate() -> None:
    ledger = TradingLedger()
    principal = register_user(
        ledger,
        "shadow@quantcopilot.local",
        "ShadowPass123!",
        role="TRADER",
        starting_cash=10_000_000.0,
    )
    account = principal["account"]
    oms = OrderService(ledger=ledger, adapter=PaperBrokerAdapter(slippage_bps=5.0))
    svc = ShadowParityService()

    # Day 1 EOD signal -> next-open OMS execution
    svc.record_eod_signals(
        "2026-11-02",
        [{"symbol": "RELIANCE", "target_weight": 0.04, "pred_q50": 0.03}],
    )
    orders, missed = svc.execute_next_open_orders(
        signal_date="2026-11-02",
        live_quotes={"RELIANCE": {"ltp": 1300.0, "spread_pct": 0.0004, "daily_volume": 5_000_000.0}},
        current_positions={},
        order_service=oms,
        account=account,
        aum_inr=10_000_000.0,
        session_open=True,
    )
    assert len(orders) == 1
    assert orders[0]["status"] == "FILLED"
    assert missed == 0

    # Simulate 19 days -> still blocked (< 20)
    nav_live = 10_000_000.0
    nav_bt = 10_000_000.0
    for d in range(1, 20):
        r_bt = 0.0012 * (1 if d % 2 == 0 else -0.5)
        r_live = r_bt - 0.0001
        nav_bt *= 1.0 + r_bt
        nav_live *= 1.0 + r_live
        entry = svc.reconcile_daily_parity(
            trade_date=f"2026-11-{d:02d}",
            live_nav=nav_live,
            bt_nav=nav_bt,
            live_ret=r_live,
            bt_ret=r_bt,
            live_fills=[1300.8],
            bt_opens=[1300.0],
            live_weights={"RELIANCE": 0.04},
            bt_weights={"RELIANCE": 0.04},
            psi_max=0.08,
        )
        assert entry["parity_ok"] is True

    ok_19, info_19 = svc.check_live_promotion_eligible(min_consecutive_days=20)
    assert ok_19 is False
    assert info_19["consecutive_parity_days"] == 19
    with pytest.raises(LiveTradingDisabled):
        build_adapter("KITE", require_shadow_parity=True, shadow_parity_streak=info_19["consecutive_parity_days"])

    # Days 20..25 -> unlocks live eligibility
    for d in range(20, 26):
        r_bt = 0.0015 * (1 if d % 2 == 0 else -0.4)
        r_live = r_bt - 0.0001
        nav_bt *= 1.0 + r_bt
        nav_live *= 1.0 + r_live
        svc.reconcile_daily_parity(
            trade_date=f"2026-11-{d:02d}",
            live_nav=nav_live,
            bt_nav=nav_bt,
            live_ret=r_live,
            bt_ret=r_bt,
            live_fills=[1300.8],
            bt_opens=[1300.0],
            live_weights={"RELIANCE": 0.04},
            bt_weights={"RELIANCE": 0.04},
            psi_max=0.08,
        )

    ok_25, info_25 = svc.check_live_promotion_eligible(min_consecutive_days=20)
    assert ok_25 is True
    assert info_25["consecutive_parity_days"] == 25
    adapter = build_adapter(
        "KITE",
        require_shadow_parity=True,
        shadow_parity_streak=info_25["consecutive_parity_days"],
        api_key="test-key",
        api_secret="test-secret",
        access_token="test-token",
    )
    assert adapter.name == "KITE"
