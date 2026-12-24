from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass

from app.config import Settings
from app.db import Database, utc_after_iso, utc_now_iso
from app.security import (
    constant_time_equals,
    generate_session_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.services.rate_limit import SlidingWindowLimiter

SESSION_COOKIE_NAME = "dewcatcher_session"
CSRF_HEADER_NAME = "x-dewcatcher-csrf"
CSRF_HEADER_DISPLAY = "X-Dewcatcher-CSRF"
CSRF_HEADER_VALUE = "1"
ACCOUNT_KEY = "account"


@dataclass(frozen=True, slots=True)
class AuthPrincipal:
    username: str
    method: str
    expires_at: str | None = None
    token_hash: str | None = None


class AuthService:
    """Operator authentication for the management UI, API, and VNC proxy."""

    def __init__(self, *, settings: Settings, db: Database) -> None:
        self._settings = settings
        self._db = db
        self._login_throttle = SlidingWindowLimiter(
            limit=settings.auth_login_rate_limit_attempts,
            window_seconds=settings.auth_login_rate_limit_window_seconds,
        )

    @property
    def enabled(self) -> bool:
        return self._settings.auth_enabled

    @property
    def session_cookie_max_age(self) -> int:
        return self._settings.auth_operator_session_ttl_seconds

    @property
    def session_cookie_secure(self) -> bool:
        return self._settings.auth_cookie_secure

    def anonymous_principal(self) -> AuthPrincipal:
        return AuthPrincipal(
            username=self._settings.auth_username,
            method="none",
        )

    def _verify_configured_password(self, password: str) -> bool:
        password_hash = self._settings.auth_password_hash.get_secret_value()
        if password_hash:
            return verify_password(password, password_hash)
        configured = self._settings.auth_password.get_secret_value()
        if not configured:
            return False
        return constant_time_equals(configured, password)

    @property
    def account_in_env(self) -> bool:
        """Whether .env sets the password, so the browser can't change it."""
        return self._settings.auth_password_configured

    async def _account(self) -> dict[str, str] | None:
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                "SELECT value FROM app_settings WHERE key = ?", (ACCOUNT_KEY,)
            )
            row = await cursor.fetchone()
        return json.loads(row["value"]) if row is not None else None

    async def setup_needed(self) -> bool:
        return self.enabled and not self.account_in_env and await self._account() is None

    async def create_account(self, username: str, password: str) -> bool:
        """Save the one account. Returns False when there already is one."""
        if not await self.setup_needed():
            return False
        value = await self._account_value(username, password)
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO app_settings (key, value, encrypted, updated_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT (key) DO NOTHING
                """,
                (ACCOUNT_KEY, value, utc_now_iso()),
            )
            await conn.commit()
        return cursor.rowcount > 0

    async def change_password(self, password: str) -> str:
        """Set a new password and end every session. Returns the username."""
        account = await self._account()
        if account is None:
            raise ValueError("There is no account to change")
        value = await self._account_value(account["username"], password)
        async with self._db.connect() as conn:
            await conn.execute(
                "UPDATE app_settings SET value = ?, updated_at = ? WHERE key = ?",
                (value, utc_now_iso(), ACCOUNT_KEY),
            )
            await conn.execute("DELETE FROM operator_sessions")
            await conn.commit()
        return account["username"]

    @staticmethod
    async def _account_value(username: str, password: str) -> str:
        password_hash = await asyncio.to_thread(hash_password, password)
        return json.dumps({"username": username, "password_hash": password_hash})

    async def authenticate_credentials(self, username: str | None, password: str) -> bool:
        """Check a password, and the username too unless it is already known."""
        if self.account_in_env:
            expected = self._settings.auth_username
            password_ok = await asyncio.to_thread(self._verify_configured_password, password)
        else:
            account = await self._account()
            if account is None:
                return False
            expected = account["username"]
            password_ok = await asyncio.to_thread(
                verify_password, password, account["password_hash"]
            )
        return (username is None or constant_time_equals(expected, username)) and password_ok

    def check_login_throttle(self, client_key: str) -> tuple[bool, float]:
        return self._login_throttle.peek(client_key)

    def record_login_failure(self, client_key: str) -> None:
        self._login_throttle.record(client_key)

    def clear_login_failures(self, client_key: str) -> None:
        self._login_throttle.clear(client_key)

    async def cleanup_expired_sessions(self) -> int:
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                "DELETE FROM operator_sessions WHERE expires_at <= ?",
                (utc_now_iso(),),
            )
            removed = cursor.rowcount
            await cursor.close()
            await conn.commit()
        return int(removed)

    async def create_session(self, username: str) -> tuple[str, str]:
        await self.cleanup_expired_sessions()
        token = generate_session_token()
        now = utc_now_iso()
        expires_at = utc_after_iso(self._settings.auth_operator_session_ttl_seconds)
        async with self._db.connect() as conn:
            await conn.execute(
                """
                INSERT INTO operator_sessions
                    (token_hash, username, created_at, expires_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (hash_token(token), username, now, expires_at, now),
            )
            await conn.commit()
        return token, expires_at

    async def validate_session_token(self, token: str) -> AuthPrincipal | None:
        token_hash = hash_token(token)
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT username, expires_at
                FROM operator_sessions
                WHERE token_hash = ?
                """,
                (token_hash,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            if row is None:
                return None
            if row["expires_at"] <= utc_now_iso():
                await conn.execute(
                    "DELETE FROM operator_sessions WHERE token_hash = ?",
                    (token_hash,),
                )
                await conn.commit()
                return None
        return AuthPrincipal(
            username=row["username"],
            method="session",
            expires_at=row["expires_at"],
            token_hash=token_hash,
        )

    async def revoke_session_token(self, token: str) -> bool:
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                "DELETE FROM operator_sessions WHERE token_hash = ?",
                (hash_token(token),),
            )
            removed = cursor.rowcount
            await cursor.close()
            await conn.commit()
        return removed > 0

    def extract_session_token(self, headers: Mapping[str, str]) -> str | None:
        cookie_header = headers.get("cookie")
        if not cookie_header:
            return None
        for part in cookie_header.split(";"):
            key, separator, value = part.strip().partition("=")
            if not separator or key != SESSION_COOKIE_NAME:
                continue
            token = value.strip()
            if len(token) >= 2 and token[0] == token[-1] == '"':
                token = token[1:-1]
            return token or None
        return None

    async def authenticate_headers(self, headers: Mapping[str, str]) -> AuthPrincipal | None:
        if not self.enabled:
            return self.anonymous_principal()

        authorization = headers.get("authorization")
        if authorization:
            scheme, _, raw_token = authorization.strip().partition(" ")
            token = raw_token.strip()
            if scheme.lower() != "bearer" or not token:
                return None
            configured = self._settings.auth_api_token.get_secret_value()
            if configured and constant_time_equals(configured, token):
                return AuthPrincipal(
                    username=self._settings.auth_username,
                    method="api_token",
                )
            return None

        session_token = self.extract_session_token(headers)
        if not session_token:
            return None
        return await self.validate_session_token(session_token)

    def csrf_header_valid(self, headers: Mapping[str, str]) -> bool:
        return headers.get(CSRF_HEADER_NAME, "").strip() == CSRF_HEADER_VALUE
