"""Role hierarchy used by OMS and risk routes."""

from __future__ import annotations

from typing import Iterable

ROLES = ("VIEWER", "ANALYST", "TRADER", "RISK_ADMIN")
_RANK = {name: idx for idx, name in enumerate(ROLES)}


def role_at_least(role: str, minimum: str) -> bool:
    return _RANK.get(role, -1) >= _RANK[minimum]


def require_any(role: str, allowed: Iterable[str]) -> bool:
    return role in set(allowed)
