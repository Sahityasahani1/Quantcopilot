"""Register, login, and rotating refresh tokens."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth.rbac import role_at_least
from app.auth.security import (
    AuthError,
    decode_token,
    decrypt_secret,
    encrypt_secret,
    hash_refresh_token,
    issue_access_token,
    issue_refresh_token,
    issue_ws_ticket,
    verify_password,
)
from app.config import settings
from app.services.ledger import (
    default_risk,
    ensure_dev_principal,
    get_ledger,
    register_user,
)
from app.services.pg_auth import (
    ensure_cached_principal,
    fetch_primary_account,
    fetch_refresh_token,
    fetch_risk,
    fetch_user_by_email,
    fetch_user_by_id,
)
from app.services.pg_mirror import (
    mirror_audit_tail,
    mirror_broker_credential,
    mirror_refresh_token,
    mirror_registration,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])

_DEV_PRINCIPAL_MIRRORED = False


class RegisterBody(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=8, max_length=200)
    role: str = "TRADER"


class LoginBody(BaseModel):
    email: str
    password: str


class RefreshBody(BaseModel):
    refresh_token: str


class BrokerCredentialsBody(BaseModel):
    broker: str = Field(min_length=2, max_length=40)
    api_key: str = Field(min_length=4, max_length=200)
    api_secret: str = Field(min_length=4, max_length=200)
    access_token: Optional[str] = None


def _public_session(user: Dict[str, Any], account: Dict[str, Any], access: str, refresh: str) -> Dict[str, Any]:
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": 15 * 60,
        "user": {"id": user["id"], "email": user["email"], "role": user["role"]},
        "account": {"id": account["id"], "name": account["name"], "kind": account["kind"], "cash": account["cash"]},
    }


def _store_refresh(user_id: str, refresh: str) -> None:
    claims = decode_token(refresh, expected_type="refresh")
    get_ledger().refresh_hashes[hash_refresh_token(refresh)] = {
        "user_id": user_id,
        "jti": claims["jti"],
        "revoked": False,
    }


def issue_session(user: Dict[str, Any], account: Dict[str, Any]) -> Dict[str, Any]:
    access = issue_access_token(user["id"], account["id"], user["role"])
    refresh = issue_refresh_token(user["id"])
    _store_refresh(user["id"], refresh)
    return _public_session(user, account, access, refresh)


async def current_principal(request: Request) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    ledger = get_ledger()
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        token = header.split(" ", 1)[1].strip()
        try:
            claims = decode_token(token, expected_type="access")
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        user = ledger.users.get(claims["sub"])
        account = ledger.accounts.get(claims["account_id"])
        if user is None or account is None:
            user, account = await ensure_cached_principal(
                ledger, claims["sub"], claims["account_id"]
            )
        if user is None or account is None or account["user_id"] != user["id"]:
            raise HTTPException(status_code=401, detail="Unknown session.")
        return user, account
    if settings.AUTH_REQUIRED:
        raise HTTPException(status_code=401, detail="Not authenticated")
    created = ensure_dev_principal(ledger)
    account = created.get("account")
    if account is None:
        raise HTTPException(status_code=401, detail="Dev account is unavailable.")
    global _DEV_PRINCIPAL_MIRRORED
    if not _DEV_PRINCIPAL_MIRRORED:
        risk = ledger.risk.setdefault(account["id"], default_risk(account["id"]))
        await mirror_registration(created["user"], account, risk)
        _DEV_PRINCIPAL_MIRRORED = True
    return created["user"], account


def require_trader(principal: Tuple[Dict[str, Any], Dict[str, Any]] = Depends(current_principal)):
    user, account = principal
    if not role_at_least(user["role"], "TRADER"):
        raise HTTPException(status_code=403, detail="Trader role is required.")
    return user, account


@router.post("/register")
async def register(body: RegisterBody) -> Dict[str, Any]:
    ledger = get_ledger()
    if body.role == "RISK_ADMIN" and any(user["role"] == "RISK_ADMIN" for user in ledger.users.values()):
        raise HTTPException(status_code=403, detail="Only an existing risk admin can grant RISK_ADMIN.")
    try:
        created = register_user(ledger, body.email, body.password, role=body.role)
    except AuthError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await mirror_registration(created["user"], created["account"], ledger.risk[created["account"]["id"]])
    session = issue_session(created["user"], created["account"])
    await mirror_refresh_token(hash_refresh_token(session["refresh_token"]), created["user"]["id"])
    return session


@router.post("/login")
async def login(body: LoginBody) -> Dict[str, Any]:
    ledger = get_ledger()
    user = await fetch_user_by_email(ledger, body.email)
    if user is None or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    account = await fetch_primary_account(ledger, user["id"])
    if account is None:
        raise HTTPException(status_code=401, detail="No account is attached to this user.")
    await fetch_risk(ledger, account["id"])
    session = issue_session(user, account)
    await mirror_refresh_token(hash_refresh_token(session["refresh_token"]), user["id"])
    return session


@router.post("/refresh")
async def refresh(body: RefreshBody) -> Dict[str, Any]:
    ledger = get_ledger()
    try:
        claims = decode_token(body.refresh_token, expected_type="refresh")
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    old_hash = hash_refresh_token(body.refresh_token)
    stored = await fetch_refresh_token(ledger, old_hash)
    if stored is None or stored["revoked"] or stored["user_id"] != claims["sub"]:
        raise HTTPException(status_code=401, detail="Refresh token is no longer valid.")
    stored["revoked"] = True
    await mirror_refresh_token(old_hash, claims["sub"], revoked=True)
    user = await fetch_user_by_id(ledger, claims["sub"])
    if user is None:
        raise HTTPException(status_code=401, detail="Unknown user.")
    account = await fetch_primary_account(ledger, user["id"])
    if account is None:
        raise HTTPException(status_code=401, detail="No account is attached to this user.")
    session = issue_session(user, account)
    await mirror_refresh_token(hash_refresh_token(session["refresh_token"]), user["id"])
    return session


@router.post("/ws-ticket")
async def create_ws_ticket(principal=Depends(current_principal)) -> Dict[str, Any]:
    user, account = principal
    return {
        "ticket": issue_ws_ticket(user["id"], account["id"], user["role"]),
        "expires_in": 60,
    }


@router.put("/broker-credentials")
async def upsert_broker_credentials(
    body: BrokerCredentialsBody,
    principal=Depends(require_trader),
) -> Dict[str, Any]:
    user, account = principal
    ledger = get_ledger()
    before = len(ledger.audit)
    broker = body.broker.strip().upper()
    payload = {
        "broker": broker,
        "api_key": body.api_key,
        "api_secret": body.api_secret,
        "access_token": body.access_token or "",
    }
    ciphertext = encrypt_secret(json.dumps(payload))
    ledger.secrets[account["id"]] = f"{broker}:{ciphertext}"
    ledger.append_audit(
        "BROKER_CREDENTIALS_UPDATED",
        "account",
        account["id"],
        account["id"],
        user["id"],
        {"broker": broker},
    )
    await mirror_broker_credential(account["id"], broker, ciphertext)
    await mirror_audit_tail(ledger, before)
    return {"configured": True, "broker": broker, "account_id": account["id"]}


@router.get("/broker-credentials")
async def get_broker_credentials_status(principal=Depends(require_trader)) -> Dict[str, Any]:
    _, account = principal
    raw = get_ledger().secrets.get(account["id"])
    if not raw or ":" not in raw:
        return {"configured": False, "broker": None, "account_id": account["id"]}
    broker, blob = raw.split(":", 1)
    # Verify envelope integrity without ever exposing secret values.
    try:
        decrypt_secret(blob)
    except AuthError:
        return {"configured": False, "broker": None, "account_id": account["id"]}
    return {"configured": True, "broker": broker, "account_id": account["id"]}
