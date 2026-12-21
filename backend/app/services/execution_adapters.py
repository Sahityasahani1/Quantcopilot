"""Broker execution adapters.

The paper adapter produces deterministic, cost-aware fills and is the default for
this build. Live Kite/Dhan adapters are deliberately fail-closed: without
credentials they raise ``BrokerNotConfigured``, and with credentials they refuse
to fabricate fills until a real broker session is wired in. This keeps the
"no synthetic production data" guarantee from Phase 2 intact.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional


class BrokerNotConfigured(RuntimeError):
    """Raised when a live adapter is selected without credentials."""


class LiveTradingDisabled(RuntimeError):
    """Raised when code attempts to route a live order in this build."""


class ExecutionAdapter(ABC):
    name: str = "ABSTRACT"

    @abstractmethod
    def submit(self, order: Dict[str, Any]) -> Dict[str, Any]:
        """Return a broker acknowledgement with broker_order_id/fill details."""

    def cancel(self, broker_order_id: str) -> Dict[str, Any]:
        raise LiveTradingDisabled(f"{self.name} cancellation is not enabled in this build.")

    def modify(self, broker_order_id: str, **changes: Any) -> Dict[str, Any]:
        raise LiveTradingDisabled(f"{self.name} modification is not enabled in this build.")

    def reconcile_open_orders(self, ledger, account_id: str) -> list:
        """Return broker orders that disagree with the local ledger (empty when in sync)."""
        return []


class PaperBrokerAdapter(ExecutionAdapter):
    """Deterministic paper fills using half-spread plus optional slippage."""

    name = "PAPER"

    def __init__(self, slippage_bps: float = 0.0) -> None:
        self.slippage_bps = float(slippage_bps)

    def submit(self, order: Dict[str, Any]) -> Dict[str, Any]:
        reference = float(order["limit_price"] if order["order_type"] == "LIMIT" else order["ltp"])
        half_spread = reference * (float(order.get("spread_pct") or 0.0) / 2.0)
        slippage = reference * self.slippage_bps / 10_000.0
        direction = 1.0 if order["side"] == "BUY" else -1.0
        fill_price = max(1e-6, reference + direction * (half_spread + slippage))
        return {
            "broker_order_id": f"PAPER-{uuid.uuid4().hex[:10]}",
            "status": "FILLED",
            "fill_price": fill_price,
            "fill_qty": float(order["qty"]),
        }


class _LiveAdapter(ExecutionAdapter):
    broker = "LIVE"

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None,
                 access_token: Optional[str] = None) -> None:
        if not (api_key and api_secret and access_token):
            raise BrokerNotConfigured(
                f"{self.broker} adapter requires api_key, api_secret and access_token."
            )
        self._credentials = (api_key, api_secret, access_token)

    def submit(self, order: Dict[str, Any]) -> Dict[str, Any]:
        raise LiveTradingDisabled(
            f"{self.broker} live routing is disabled in this build; use PAPER or configure a broker worker."
        )


class KiteBrokerAdapter(_LiveAdapter):
    name = "KITE"
    broker = "Zerodha Kite Connect"


class DhanBrokerAdapter(_LiveAdapter):
    name = "DHAN"
    broker = "DhanHQ"


_ADAPTERS = {
    "PAPER": PaperBrokerAdapter,
    "KITE": KiteBrokerAdapter,
    "DHAN": DhanBrokerAdapter,
}


def build_adapter(
    kind: str,
    require_shadow_parity: bool = False,
    shadow_parity_streak: int = 0,
    min_parity_days: int = 20,
    **kwargs: Any,
) -> ExecutionAdapter:
    key = str(kind or "PAPER").upper()
    if key not in _ADAPTERS:
        raise ValueError(f"Unknown broker adapter: {kind}")
    if key != "PAPER" and require_shadow_parity and shadow_parity_streak < min_parity_days:
        raise LiveTradingDisabled(
            f"{key} live routing blocked: {shadow_parity_streak}/{min_parity_days} consecutive shadow parity days."
        )
    return _ADAPTERS[key](**kwargs)
