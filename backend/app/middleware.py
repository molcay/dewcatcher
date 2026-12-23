from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from starlette.responses import JSONResponse

from app.config import Settings
from app.services.auth import AuthService
from app.services.rate_limit import SlidingWindowLimiter

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "font-src 'self' https://cdn.jsdelivr.net; "
    "connect-src 'self' ws: wss:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)
# FastAPI's bundled Swagger UI and ReDoc pages initialize via inline scripts.
DOCS_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.jsdelivr.net; "
    "font-src 'self' https://cdn.jsdelivr.net; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

PUBLIC_API_PATHS = frozenset(
    {
        "/api/health",
        "/api/auth/status",
        "/api/auth/login",
        "/api/auth/setup",
        "/api/auth/logout",
    }
)
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _header_map(scope: Mapping[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers", []):
        name = raw_name.decode("latin-1").lower()
        value = raw_value.decode("latin-1")
        if name in headers:
            separator = "; " if name == "cookie" else ", "
            headers[name] = f"{headers[name]}{separator}{value}"
        else:
            headers[name] = value
    return headers


def _client_key(scope: Mapping[str, Any]) -> str:
    client = scope.get("client")
    if client and client[0]:
        return str(client[0])
    return "unknown"


def _is_docs_path(path: str) -> bool:
    return (
        path == "/redoc"
        or path.startswith("/redoc/")
        or path == "/docs"
        or path.startswith("/docs/")
    )


def _path_requires_auth(path: str) -> bool:
    if path == "/api" or path.startswith("/api/"):
        return path not in PUBLIC_API_PATHS
    if path == "/vnc" or path.startswith("/vnc/"):
        return True
    return path == "/openapi.json" or _is_docs_path(path)


async def _reject_websocket(
    scope: Mapping[str, Any],
    send: Any,
    *,
    code: int,
    reason: str,
) -> None:
    requested = list(scope.get("subprotocols") or [])
    subprotocol = "binary" if "binary" in requested else None
    await send({"type": "websocket.accept", "subprotocol": subprotocol})
    await send({"type": "websocket.close", "code": code, "reason": reason})


class SecurityHeadersMiddleware:
    """Add hardening response headers and hide the Server header."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers = [(name, value) for name, value in headers if name.lower() != b"server"]

                def set_header(name: bytes, value: bytes) -> None:
                    lower = name.lower()
                    headers[:] = [
                        (existing_name, existing_value)
                        for existing_name, existing_value in headers
                        if existing_name.lower() != lower
                    ]
                    headers.append((name, value))

                set_header(b"x-content-type-options", b"nosniff")
                set_header(b"x-frame-options", b"DENY")
                set_header(b"referrer-policy", b"no-referrer")
                set_header(
                    b"permissions-policy",
                    b"camera=(), microphone=(), geolocation=(), payment=(), usb=(), "
                    b"clipboard-write=(self)",
                )
                set_header(b"cross-origin-opener-policy", b"same-origin")
                set_header(b"cross-origin-resource-policy", b"same-origin")
                csp = (
                    DOCS_CONTENT_SECURITY_POLICY if _is_docs_path(path) else CONTENT_SECURITY_POLICY
                )
                set_header(b"content-security-policy", csp.encode("latin-1"))
                if scope.get("scheme") == "https":
                    set_header(
                        b"strict-transport-security",
                        b"max-age=31536000; includeSubDomains",
                    )

                if path == "/api" or path.startswith("/api/"):
                    cache_control = None
                    for name, value in headers:
                        if name.lower() == b"cache-control":
                            cache_control = value
                            break
                    if cache_control is None:
                        set_header(b"cache-control", b"no-store")

                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RateLimitMiddleware:
    """Apply a per-client sliding-window rate limit to API and VNC requests."""

    def __init__(self, app: Any, *, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self._limiter: SlidingWindowLimiter | None = None
        if settings.rate_limit_enabled:
            self._limiter = SlidingWindowLimiter(
                limit=settings.rate_limit_requests,
                window_seconds=settings.rate_limit_window_seconds,
            )

    def _is_limited_path(self, path: str) -> bool:
        if path == "/api/health":
            return False
        return (
            path == "/api" or path.startswith("/api/") or path == "/vnc" or path.startswith("/vnc/")
        )

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope["type"]
        if self._limiter is None or scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not self._is_limited_path(path):
            await self.app(scope, receive, send)
            return

        allowed, retry_after = self._limiter.allow(_client_key(scope))
        if allowed:
            await self.app(scope, receive, send)
            return

        if scope_type == "websocket":
            await _reject_websocket(
                scope,
                send,
                code=4429,
                reason="Rate limit exceeded",
            )
            return

        response = JSONResponse(
            {"detail": "Too many requests. Try again later."},
            status_code=429,
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )
        await response(scope, receive, send)


class AuthMiddleware:
    """Enforce optional operator authentication and CSRF protection."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope["type"]
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        auth: AuthService | None = scope["app"].state.auth_service
        if auth is None or not auth.enabled:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        headers = _header_map(scope)

        if scope_type == "websocket":
            if path == "/vnc" or path.startswith("/vnc/"):
                principal = await auth.authenticate_headers(headers)
                if principal is None:
                    await _reject_websocket(
                        scope,
                        send,
                        code=4401,
                        reason="Authentication required",
                    )
                    return
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        requires_auth = _path_requires_auth(path)

        if not requires_auth and not (
            method in MUTATING_METHODS and path.startswith("/api/") and path != "/api/auth/login"
        ):
            await self.app(scope, receive, send)
            return

        principal = await auth.authenticate_headers(headers)
        if requires_auth and principal is None:
            response = JSONResponse(
                {"detail": "Authentication required"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        if (
            method in MUTATING_METHODS
            and path.startswith("/api/")
            and path != "/api/auth/login"
            and principal is not None
            and principal.method == "session"
            and not auth.csrf_header_valid(headers)
        ):
            response = JSONResponse(
                {"detail": "Missing or invalid CSRF header"},
                status_code=403,
            )
            await response(scope, receive, send)
            return

        if principal is not None:
            scope.setdefault("state", {})["principal"] = principal
        await self.app(scope, receive, send)
