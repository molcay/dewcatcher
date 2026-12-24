from __future__ import annotations

import ipaddress
import math
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.api.deps import AuthDep
from app.schemas.auth import AccountSetup, AuthStatusOut, LoginRequest, PasswordChange
from app.services.auth import (
    CSRF_HEADER_DISPLAY,
    SESSION_COOKIE_NAME,
    AuthPrincipal,
    AuthService,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_key(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _is_private_address(hostname: str | None) -> bool:
    """Whether a browser used an address that strangers on the internet can't open."""
    if not hostname:
        return False
    try:
        return not ipaddress.ip_address(hostname).is_global
    except ValueError:
        return "." not in hostname or hostname.endswith(
            (".local", ".lan", ".internal", ".home.arpa")
        )


async def _status_payload(auth: AuthService, principal: AuthPrincipal | None) -> dict[str, Any]:
    if not auth.enabled:
        principal = auth.anonymous_principal()
    return {
        "auth_enabled": auth.enabled,
        "authenticated": principal is not None,
        "setup_needed": await auth.setup_needed(),
        "password_in_env": auth.account_in_env,
        "username": principal.username if principal else None,
        "auth_method": principal.method if principal else None,
        "session_expires_at": principal.expires_at if principal else None,
        "csrf_header": CSRF_HEADER_DISPLAY,
    }


def _check_throttle(auth: AuthService, client_key: str) -> None:
    allowed, retry_after = auth.check_login_throttle(client_key)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Try again later.",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )


async def _start_session(auth: AuthService, response: Response, username: str) -> dict[str, Any]:
    token, expires_at = await auth.create_session(username)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=auth.session_cookie_max_age,
        httponly=True,
        secure=auth.session_cookie_secure,
        samesite="lax",
        path="/",
    )
    principal = AuthPrincipal(username=username, method="session", expires_at=expires_at)
    return await _status_payload(auth, principal)


@router.get("/status", response_model=AuthStatusOut)
async def read_auth_status(request: Request, auth: AuthDep) -> dict[str, Any]:
    return await _status_payload(auth, await auth.authenticate_headers(request.headers))


@router.post("/setup", response_model=AuthStatusOut)
async def set_up_account(
    payload: AccountSetup, request: Request, response: Response, auth: AuthDep
) -> dict[str, Any]:
    """Create the account on the first visit, and sign in to it."""
    # There is no session yet for the middleware to protect.
    if not auth.csrf_header_valid(request.headers):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Missing or invalid CSRF header"
        )
    # On a public address, a stranger could get here before the owner does.
    if not _is_private_address(request.url.hostname):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Create the account from the server itself first: open "
            "http://127.0.0.1:8080 there, or through an SSH tunnel",
        )
    if not await auth.create_account(payload.username, payload.password):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Dewcatcher is already set up"
        )
    return await _start_session(auth, response, payload.username)


@router.post("/password", response_model=AuthStatusOut)
async def change_password(
    payload: PasswordChange, request: Request, response: Response, auth: AuthDep
) -> dict[str, Any]:
    """Change the password and sign out every other browser."""
    if not auth.enabled or auth.account_in_env:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The password is set in .env, so change it there",
        )
    client_key = _client_key(request)
    _check_throttle(auth, client_key)
    if not await auth.authenticate_credentials(None, payload.current_password):
        auth.record_login_failure(client_key)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="The current password is wrong"
        )
    username = await auth.change_password(payload.new_password)
    return await _start_session(auth, response, username)


@router.post("/login", response_model=AuthStatusOut)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    auth: AuthDep,
) -> dict[str, Any]:
    if not auth.enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Authentication is not enabled",
        )

    client_key = _client_key(request)
    _check_throttle(auth, client_key)
    if not await auth.authenticate_credentials(payload.username, payload.password):
        auth.record_login_failure(client_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    auth.clear_login_failures(client_key)
    existing_token = auth.extract_session_token(request.headers)
    if existing_token:
        await auth.revoke_session_token(existing_token)
    return await _start_session(auth, response, payload.username)


@router.post("/logout", response_model=AuthStatusOut)
async def logout(
    request: Request,
    response: Response,
    auth: AuthDep,
) -> dict[str, Any]:
    token = auth.extract_session_token(request.headers)
    if token:
        await auth.revoke_session_token(token)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=auth.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return await _status_payload(auth, None)
