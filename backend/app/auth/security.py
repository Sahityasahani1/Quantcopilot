"""
Password hashing (scrypt) and HS256 JWT access tokens.

stdlib only, so the API does not depend on PyJWT or argon2-cffi being installed.
Scrypt is a memory-hard password hash. Tokens are HMAC-SHA256, short-lived,
and never include broker secrets.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Dict

from app.config import settings

ACCESS_TTL_SECONDS = 15 * 60
REFRESH_TTL_SECONDS = 7 * 24 * 60 * 60


class AuthError(Exception):
    """Invalid credentials, expired token, or bad signature."""


def hash_password(password: str) -> str:
    if len(password) < 8:
        raise AuthError("Password must be at least 8 characters.")
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("ascii"), n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt, digest_hex = stored.split("$", 2)
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("ascii"), n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(digest.hex(), digest_hex)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign(header_payload: str) -> str:
    mac = hmac.new(settings.SECRET_KEY.encode("utf-8"), header_payload.encode("ascii"), hashlib.sha256).digest()
    return _b64url(mac)


def encode_token(claims: Dict[str, Any], ttl_seconds: int) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    body = dict(claims)
    body["exp"] = int(time.time()) + int(ttl_seconds)
    payload = _b64url(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{header}.{payload}"
    return f"{signing_input}.{_sign(signing_input)}"


def decode_token(token: str, expected_type: str = "access") -> Dict[str, Any]:
    try:
        header_b64, payload_b64, sig = token.split(".")
    except ValueError as exc:
        raise AuthError("Malformed token.") from exc
    signing_input = f"{header_b64}.{payload_b64}"
    if not hmac.compare_digest(_sign(signing_input), sig):
        raise AuthError("Invalid token signature.")
    try:
        claims = json.loads(_b64url_decode(payload_b64))
    except (json.JSONDecodeError, ValueError) as exc:
        raise AuthError("Malformed token payload.") from exc
    if int(claims.get("exp", 0)) < int(time.time()):
        raise AuthError("Token expired.")
    if claims.get("typ") != expected_type:
        raise AuthError("Unexpected token type.")
    return claims


def issue_access_token(user_id: str, account_id: str, role: str) -> str:
    return encode_token(
        {
            "sub": user_id,
            "account_id": account_id,
            "role": role,
            "jti": secrets.token_hex(16),
            "typ": "access",
        },
        ACCESS_TTL_SECONDS,
    )


def issue_refresh_token(user_id: str) -> str:
    return encode_token(
        {"sub": user_id, "jti": secrets.token_hex(16), "typ": "refresh"},
        REFRESH_TTL_SECONDS,
    )


def issue_ws_ticket(user_id: str, account_id: str, role: str, ttl_seconds: int = 60) -> str:
    """Short-lived single-purpose token for WebSocket handshake authentication."""
    return encode_token(
        {
            "sub": user_id,
            "account_id": account_id,
            "role": role,
            "jti": secrets.token_hex(16),
            "typ": "ws",
        },
        ttl_seconds,
    )


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def encrypt_secret(plaintext: str) -> str:
    """Authenticated XOR stream (HMAC-SHA256 counter) so broker secrets are not stored in clear text."""
    key = hashlib.sha256(b"qc-broker-secret|" + settings.SECRET_KEY.encode("utf-8")).digest()
    nonce = secrets.token_bytes(16)
    data = plaintext.encode("utf-8")
    stream = _keystream(key, nonce, len(data))
    cipher = bytes(a ^ b for a, b in zip(data, stream))
    mac = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
    return _b64url(nonce + mac + cipher)


def decrypt_secret(blob: str) -> str:
    raw = _b64url_decode(blob)
    if len(raw) < 16 + 32:
        raise AuthError("Corrupt secret blob.")
    nonce, mac, cipher = raw[:16], raw[16:48], raw[48:]
    key = hashlib.sha256(b"qc-broker-secret|" + settings.SECRET_KEY.encode("utf-8")).digest()
    expected = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        raise AuthError("Secret authentication failed.")
    stream = _keystream(key, nonce, len(cipher))
    plain = bytes(a ^ b for a, b in zip(cipher, stream))
    return plain.decode("utf-8")


def _keystream(key: bytes, nonce: bytes, nbytes: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < nbytes:
        block = hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:nbytes])
