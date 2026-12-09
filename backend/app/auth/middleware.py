"""Reject unauthenticated calls when AUTH_REQUIRED is on. Development leaves it off."""

from __future__ import annotations

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.auth.security import AuthError, decode_token
from app.config import settings

_PUBLIC_PREFIXES = ("/docs", "/redoc", "/openapi.json")
_PUBLIC_PATHS = {
    "/health",
    "/health/live",
    "/health/ready",
    "/metrics",
    "/api/v1/auth/login",
    "/api/v1/auth/register",
    "/api/v1/auth/refresh",
    "/api/v1/openapi.json",
}


def is_public_path(path: str) -> bool:
    if path in _PUBLIC_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in _PUBLIC_PREFIXES)


class AuthGateMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if not settings.AUTH_REQUIRED or request.method == "OPTIONS" or is_public_path(request.url.path):
            return await call_next(request)
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer "):
            return JSONResponse(status_code=401, content={"detail": "Not authenticated"})
        token = header.split(" ", 1)[1].strip()
        try:
            decode_token(token, expected_type="access")
        except AuthError as exc:
            return JSONResponse(status_code=401, content={"detail": str(exc)})
        return await call_next(request)
