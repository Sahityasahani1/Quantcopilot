"""In-process multi-tenant ledger. PostgreSQL is a write-through mirror when the pool is up."""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from app.auth.security import hash_password

DEV_EMAIL = "dev@quantcopilot.local"
DEV_PASSWORD = "dev-password"

PosKey = Tuple[str, str, str, str]


class TradingLedger:
    def __init__(self) -> None:
        self.users: Dict[str, Dict[str, Any]] = {}
        self.accounts: Dict[str, Dict[str, Any]] = {}
        self.risk: Dict[str, Dict[str, Any]] = {}
        self.orders: Dict[str, Dict[str, Any]] = {}
        self.executions: List[Dict[str, Any]] = []
        self.audit: List[Dict[str, Any]] = []
        self.positions: Dict[PosKey, Dict[str, Any]] = {}
        self.refresh_hashes: Dict[str, Dict[str, Any]] = {}
        self.ops: Dict[str, List[float]] = {}
        self.secrets: Dict[str, str] = {}

    def user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        needle = email.strip().lower()
        for user in self.users.values():
            if user["email"] == needle:
                return user
        return None

    def accounts_for_user(self, user_id: str) -> List[Dict[str, Any]]:
        return [a for a in self.accounts.values() if a["user_id"] == user_id]

    def primary_account(self, user_id: str) -> Optional[Dict[str, Any]]:
        owned = self.accounts_for_user(user_id)
        return owned[0] if owned else None

    def position_qty(self, account_id: str, symbol: str, product_type: str, exchange: str = "NSE") -> float:
        row = self.positions.get((account_id, symbol, exchange, product_type))
        return float(row["qty"]) if row else 0.0

    def find_order_by_client_id(self, account_id: str, client_order_id: str) -> Optional[Dict[str, Any]]:
        for order in self.orders.values():
            if order["account_id"] == account_id and order["client_order_id"] == client_order_id:
                return order
        return None

    def append_audit(
        self,
        event_type: str,
        entity_type: str,
        entity_id: str,
        account_id: Optional[str],
        actor_id: Optional[str],
        payload: Dict[str, Any],
        ip_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        event = {
            "id": str(uuid.uuid4()),
            "actor_id": actor_id,
            "account_id": account_id,
            "event_type": event_type,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "payload": payload,
            "ip_address": ip_address,
            "created_at": time.time(),
        }
        self.audit.append(event)
        return event


_LEDGER = TradingLedger()


def get_ledger() -> TradingLedger:
    return _LEDGER


def reset_ledger() -> TradingLedger:
    global _LEDGER
    _LEDGER = TradingLedger()
    return _LEDGER


def default_risk(account_id: str) -> Dict[str, Any]:
    return {
        "account_id": account_id,
        "max_var_pct": 2.5,
        "gnn_sensitivity": "BALANCED",
        "daily_drawdown_limit_pct": 5.0,
        "max_order_notional": 5_000_000.0,
        "max_open_positions": 25,
        "auto_hedge_enabled": True,
        "trading_halted": False,
    }


def register_user(
    ledger: TradingLedger,
    email: str,
    password: str,
    role: str = "TRADER",
    starting_cash: float = 500_000.0,
    account_kind: str = "PAPER",
) -> Dict[str, Any]:
    email_n = email.strip().lower()
    if ledger.user_by_email(email_n):
        raise ValueError("Email is already registered.")
    if role not in ("VIEWER", "ANALYST", "TRADER", "RISK_ADMIN"):
        raise ValueError("Unknown role.")
    user_id = str(uuid.uuid4())
    account_id = str(uuid.uuid4())
    user = {
        "id": user_id,
        "email": email_n,
        "password_hash": hash_password(password),
        "role": role,
    }
    account = {
        "id": account_id,
        "user_id": user_id,
        "name": "Primary",
        "kind": account_kind,
        "cash": float(starting_cash),
        "intraday_drawdown_pct": 0.0,
    }
    ledger.users[user_id] = user
    ledger.accounts[account_id] = account
    ledger.risk[account_id] = default_risk(account_id)
    ledger.append_audit("USER_REGISTERED", "user", user_id, account_id, user_id, {"role": role})
    return {"user": user, "account": account}


def ensure_dev_principal(ledger: TradingLedger) -> Dict[str, Any]:
    existing = ledger.user_by_email(DEV_EMAIL)
    if existing:
        account = ledger.primary_account(existing["id"])
        return {"user": existing, "account": account}
    return register_user(ledger, DEV_EMAIL, DEV_PASSWORD, role="TRADER")
