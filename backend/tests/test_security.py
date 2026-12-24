from __future__ import annotations

import hashlib
import io
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from app import cli
from app.config import Settings
from app.db import Database, utc_now_iso
from app.main import create_app
from app.security import (
    constant_time_equals,
    generate_session_token,
    hash_password,
    hash_token,
    is_valid_password_hash,
    verify_password,
)
from app.services.auth import (
    CSRF_HEADER_DISPLAY,
    CSRF_HEADER_VALUE,
    SESSION_COOKIE_NAME,
)
from app.services.rate_limit import SlidingWindowLimiter
from tests.conftest import FakeDocker, Harness, make_settings


def auth_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "auth_enabled": True,
        "auth_username": "operator",
        "auth_password": "correct horse battery",
        "auth_api_token": "api-token-1234567890",
    }
    values.update(overrides)
    return make_settings(tmp_path, **values)


@asynccontextmanager
async def auth_client(
    settings: Settings,
    *,
    base_url: str = "http://test",
) -> Any:
    fake_docker = FakeDocker()
    app = create_app(settings=settings, docker_backend=fake_docker)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=base_url) as client:
            yield app, client, fake_docker


def test_security_helpers_hash_passwords_and_tokens() -> None:
    first = hash_password("s3cret-password")
    second = hash_password("s3cret-password")

    assert first.startswith("scrypt$")
    assert first != second
    assert is_valid_password_hash(first)
    assert verify_password("s3cret-password", first)
    assert not verify_password("wrong-password", first)
    assert not verify_password("s3cret-password", "not-a-hash")
    assert not is_valid_password_hash("scrypt$bad")
    with pytest.raises(ValueError, match="empty"):
        hash_password("")

    assert hash_token("token") == hashlib.sha256(b"token").hexdigest()
    assert constant_time_equals("same", "same")
    assert not constant_time_equals("same", "different")
    assert generate_session_token() != generate_session_token()


def test_password_hash_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("super-secret-password\n"))
    assert cli.main(["hash-password"]) == 0
    encoded = capsys.readouterr().out.strip()
    assert is_valid_password_hash(encoded)
    assert verify_password("super-secret-password", encoded)

    monkeypatch.setattr(sys, "stdin", io.StringIO("short\n"))
    assert cli.main(["hash-password"]) == 1
    assert "at least 8" in capsys.readouterr().err

    assert cli.main(["unknown"]) == 2
    assert "Usage:" in capsys.readouterr().err


def test_settings_validate_auth_configuration(tmp_path: Path) -> None:
    assert not make_settings(tmp_path, auth_enabled=True).auth_password_configured
    with pytest.raises(ValidationError, match="at least 8 characters"):
        make_settings(tmp_path, auth_enabled=True, auth_password="short")
    with pytest.raises(ValidationError, match="valid scrypt password hash"):
        make_settings(tmp_path, auth_enabled=True, auth_password_hash="invalid")
    with pytest.raises(ValidationError, match="AUTH_USERNAME must not be empty"):
        make_settings(
            tmp_path,
            auth_enabled=True,
            auth_username="   ",
            auth_password="long-enough-password",
        )
    with pytest.raises(ValidationError, match="AUTH_API_TOKEN must be at least 16"):
        make_settings(
            tmp_path,
            auth_enabled=True,
            auth_password="long-enough-password",
            auth_api_token="too-short",
        )

    disabled = make_settings(tmp_path)
    assert not disabled.auth_enabled
    assert disabled.allowed_hosts_list == ["*"]
    hosts = make_settings(tmp_path, allowed_hosts=" dew.example, localhost ,dew.example ")
    assert hosts.allowed_hosts_list == ["dew.example", "localhost"]
    wildcard = make_settings(tmp_path, allowed_hosts="dew.example,*")
    assert wildcard.allowed_hosts_list == ["*"]


def test_settings_load_secret_files_and_mask_secrets(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    password_file = secrets_dir / "auth_password"
    password_file.write_text("file-password-123\n", encoding="utf-8")
    api_token_file = secrets_dir / "auth_api_token"
    api_token_file.write_text("file-api-token-1234567890\n", encoding="utf-8")
    ntfy_file = secrets_dir / "ntfy_token"
    ntfy_file.write_text("ntfy-file-token\n", encoding="utf-8")
    webhook_file = secrets_dir / "webhook_token"
    webhook_file.write_text("webhook-file-token\n", encoding="utf-8")
    discord_file = secrets_dir / "discord_webhook"
    discord_file.write_text("https://discord.example/api/webhooks/1/abc\n", encoding="utf-8")

    settings = make_settings(
        tmp_path,
        auth_enabled=True,
        auth_password="inline-password",
        auth_password_file=str(password_file),
        auth_api_token_file=str(api_token_file),
        ntfy_token_file=str(ntfy_file),
        webhook_token_file=str(webhook_file),
        discord_webhook_url_file=str(discord_file),
    )

    assert settings.auth_password.get_secret_value() == "file-password-123"
    assert settings.auth_api_token.get_secret_value() == "file-api-token-1234567890"
    assert settings.ntfy_token.get_secret_value() == "ntfy-file-token"
    assert settings.webhook_token.get_secret_value() == "webhook-file-token"
    assert (
        settings.discord_webhook_url.get_secret_value()
        == "https://discord.example/api/webhooks/1/abc"
    )
    assert "file-password-123" not in repr(settings)
    assert "ntfy-file-token" not in str(settings.ntfy_token)
    assert "ntfy-file-token" not in repr(settings)

    hash_file = secrets_dir / "auth_password_hash"
    encoded = hash_password("hashed-password")
    hash_file.write_text(f"{encoded}\n", encoding="utf-8")
    hashed = make_settings(tmp_path, auth_enabled=True, auth_password_hash_file=str(hash_file))
    assert hashed.auth_password_hash.get_secret_value() == encoded

    with pytest.raises(ValidationError, match="Could not read AUTH_PASSWORD secret file"):
        make_settings(
            tmp_path,
            auth_enabled=True,
            auth_password_file=str(secrets_dir / "missing"),
        )
    with pytest.raises(ValidationError, match="URL must start with http"):
        make_settings(tmp_path, discord_webhook_url_file=str(ntfy_file))


def test_rate_limiter_sliding_window_behavior() -> None:
    limiter = SlidingWindowLimiter(limit=2, window_seconds=10.0)

    assert limiter.allow("a", now=0.0) == (True, 0.0)
    assert limiter.allow("a", now=1.0) == (True, 0.0)
    allowed, retry_after = limiter.allow("a", now=2.0)
    assert not allowed
    assert retry_after == pytest.approx(8.0)
    assert limiter.peek("a", now=2.0)[0] is False
    assert limiter.peek("b", now=2.0) == (True, 0.0)
    assert limiter.allow("b", now=2.0)[0] is True
    assert limiter.allow("a", now=10.0)[0] is True

    limiter.clear("a")
    assert limiter.peek("a", now=10.0) == (True, 0.0)
    limiter.record("c", now=10.0)
    limiter.record("c", now=11.0)
    assert limiter.peek("c", now=11.0)[0] is False
    limiter.reset()
    assert limiter.peek("c", now=11.0) == (True, 0.0)

    capped = SlidingWindowLimiter(limit=10, window_seconds=60.0, max_keys=2)
    for key in ("a", "b", "c"):
        capped.allow(key, now=0.0)
    assert len(capped._hits) <= 2


async def test_auth_disabled_behavior_is_backward_compatible(harness: Harness) -> None:
    status = await harness.client.get("/api/auth/status")
    assert status.status_code == 200
    assert status.json() == {
        "auth_enabled": False,
        "authenticated": True,
        "setup_needed": False,
        "password_in_env": False,
        "username": "admin",
        "auth_method": "none",
        "session_expires_at": None,
        "csrf_header": CSRF_HEADER_DISPLAY,
    }
    login = await harness.client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "anything"},
    )
    assert login.status_code == 400
    assert login.json()["detail"] == "Authentication is not enabled"
    assert (await harness.client.get("/api/stores")).status_code == 200


async def test_auth_enabled_protects_api_docs_and_vnc_routes(tmp_path: Path) -> None:
    settings = auth_settings(tmp_path)
    static_dir = settings.static_dir
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text("<html>login shell</html>", encoding="utf-8")
    (static_dir / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")

    async with auth_client(settings) as (app, client, _):
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/assets/app.js")).status_code == 200
        assert (await client.get("/api/health")).status_code == 200

        status = await client.get("/api/auth/status")
        assert status.status_code == 200
        assert status.json()["auth_enabled"] is True
        assert status.json()["authenticated"] is False

        for path in (
            "/api/stores",
            "/api/runs",
            "/api/claimed-items",
            "/api/drop-workers",
            "/api/notifications/status",
            "/docs",
            "/redoc",
            "/openapi.json",
        ):
            response = await client.get(path)
            assert response.status_code == 401, path
            assert response.headers["www-authenticate"] == "Bearer"
            assert response.json()["detail"] == "Authentication required"

        login = await client.post(
            "/api/auth/login",
            json={"username": "operator", "password": "correct horse battery"},
        )
        assert login.status_code == 200
        assert (await client.get("/docs")).status_code == 200
        openapi = await client.get("/openapi.json")
        assert openapi.status_code == 200
        assert openapi.json()["info"]["title"] == "Dewcatcher"
        assert "/api/auth/login" in openapi.json()["paths"]
        assert (await client.get("/api/stores")).status_code == 200


async def test_login_cookie_session_csrf_and_logout(tmp_path: Path) -> None:
    settings = auth_settings(tmp_path)
    async with auth_client(settings) as (app, client, _):
        bad = await client.post(
            "/api/auth/login",
            json={"username": "operator", "password": "wrong-password"},
        )
        assert bad.status_code == 401
        assert bad.json()["detail"] == "Invalid username or password"

        login = await client.post(
            "/api/auth/login",
            json={"username": "operator", "password": "correct horse battery"},
        )
        assert login.status_code == 200
        payload = login.json()
        assert payload["auth_enabled"] is True
        assert payload["authenticated"] is True
        assert payload["username"] == "operator"
        assert payload["auth_method"] == "session"
        assert payload["session_expires_at"] is not None

        set_cookie = login.headers["set-cookie"]
        assert f"{SESSION_COOKIE_NAME}=" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=lax" in set_cookie
        assert "Path=/" in set_cookie
        assert f"Max-Age={settings.auth_operator_session_ttl_seconds}" in set_cookie
        assert "Secure" not in set_cookie

        token = client.cookies.get(SESSION_COOKIE_NAME)
        assert token
        async with app.state.db.connect() as conn:
            cursor = await conn.execute("SELECT token_hash, username FROM operator_sessions")
            rows = [dict(row) for row in await cursor.fetchall()]
            await cursor.close()
        assert rows == [{"token_hash": hash_token(token), "username": "operator"}]
        assert token not in str(rows)

        status = await client.get("/api/auth/status")
        assert status.json()["authenticated"] is True
        assert status.json()["auth_method"] == "session"
        assert (await client.get("/api/stores")).status_code == 200

        missing_csrf = await client.patch("/api/stores/steam", json={"enabled": True})
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["detail"] == "Missing or invalid CSRF header"

        invalid_csrf = await client.patch(
            "/api/stores/steam",
            json={"enabled": True},
            headers={CSRF_HEADER_DISPLAY: "0"},
        )
        assert invalid_csrf.status_code == 403

        updated = await client.patch(
            "/api/stores/steam",
            json={"enabled": True},
            headers={CSRF_HEADER_DISPLAY: CSRF_HEADER_VALUE},
        )
        assert updated.status_code == 200
        assert updated.json()["enabled"] is True

        logout_without_csrf = await client.post("/api/auth/logout")
        assert logout_without_csrf.status_code == 403

        logout = await client.post(
            "/api/auth/logout",
            headers={CSRF_HEADER_DISPLAY: CSRF_HEADER_VALUE},
        )
        assert logout.status_code == 200
        assert logout.json()["authenticated"] is False
        assert client.cookies.get(SESSION_COOKIE_NAME) is None
        assert (await client.get("/api/stores")).status_code == 401

        async with app.state.db.connect() as conn:
            cursor = await conn.execute("SELECT COUNT(*) AS count FROM operator_sessions")
            assert (await cursor.fetchone())["count"] == 0
            await cursor.close()


async def test_login_with_password_hash_and_secure_cookie(tmp_path: Path) -> None:
    encoded = hash_password("hashed-password-123")
    settings = auth_settings(
        tmp_path,
        auth_username="ops",
        auth_password="ignored-inline-password",
        auth_password_hash=encoded,
        auth_cookie_secure=True,
    )
    async with auth_client(settings) as (_, client, _):
        rejected_inline = await client.post(
            "/api/auth/login",
            json={"username": "ops", "password": "ignored-inline-password"},
        )
        assert rejected_inline.status_code == 401

        login = await client.post(
            "/api/auth/login",
            json={"username": "ops", "password": "hashed-password-123"},
        )
        assert login.status_code == 200
        assert "Secure" in login.headers["set-cookie"]
        assert login.json()["username"] == "ops"


async def test_bearer_api_token_authentication_skips_csrf(tmp_path: Path) -> None:
    settings = auth_settings(tmp_path)
    headers = {"Authorization": f"Bearer {settings.auth_api_token.get_secret_value()}"}
    async with auth_client(settings) as (_, client, _):
        status = await client.get("/api/auth/status", headers=headers)
        assert status.status_code == 200
        assert status.json()["authenticated"] is True
        assert status.json()["auth_method"] == "api_token"
        assert status.json()["username"] == "operator"

        assert (await client.get("/api/stores", headers=headers)).status_code == 200
        updated = await client.patch(
            "/api/stores/steam",
            json={"enabled": True},
            headers=headers,
        )
        assert updated.status_code == 200
        assert updated.json()["enabled"] is True

        invalid = await client.get(
            "/api/stores",
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert invalid.status_code == 401
        non_bearer = await client.get(
            "/api/stores",
            headers={"Authorization": "Basic dXNlcjpwYXNz"},
        )
        assert non_bearer.status_code == 401


async def test_expired_session_is_rejected_and_deleted(tmp_path: Path) -> None:
    settings = auth_settings(tmp_path)
    async with auth_client(settings) as (app, client, _):
        login = await client.post(
            "/api/auth/login",
            json={"username": "operator", "password": "correct horse battery"},
        )
        assert login.status_code == 200
        token = client.cookies.get(SESSION_COOKIE_NAME)
        assert token
        async with app.state.db.connect() as conn:
            await conn.execute(
                "UPDATE operator_sessions SET expires_at = ? WHERE token_hash = ?",
                ("2000-01-01T00:00:00.000Z", hash_token(token)),
            )
            await conn.commit()

        response = await client.get("/api/stores")
        assert response.status_code == 401
        status = await client.get("/api/auth/status")
        assert status.json()["authenticated"] is False
        async with app.state.db.connect() as conn:
            cursor = await conn.execute("SELECT COUNT(*) AS count FROM operator_sessions")
            assert (await cursor.fetchone())["count"] == 0
            await cursor.close()


async def test_startup_cleans_expired_operator_sessions(tmp_path: Path) -> None:
    settings = auth_settings(tmp_path)
    db = Database(settings.db_path)
    await db.initialize()
    async with db.connect() as conn:
        for token, expires_at in (
            ("expired-token", "2000-01-01T00:00:00.000Z"),
            ("active-token", "2999-01-01T00:00:00.000Z"),
        ):
            await conn.execute(
                """
                INSERT INTO operator_sessions
                    (token_hash, username, created_at, expires_at, last_seen_at)
                VALUES (?, 'operator', ?, ?, ?)
                """,
                (hash_token(token), utc_now_iso(), expires_at, utc_now_iso()),
            )
        await conn.commit()

    app = create_app(settings=settings, docker_backend=FakeDocker())
    async with app.router.lifespan_context(app):
        async with db.connect() as conn:
            cursor = await conn.execute("SELECT token_hash FROM operator_sessions")
            rows = [row["token_hash"] for row in await cursor.fetchall()]
            await cursor.close()
    assert rows == [hash_token("active-token")]


async def test_login_rate_limit_blocks_repeated_failures(tmp_path: Path) -> None:
    settings = auth_settings(
        tmp_path,
        auth_login_rate_limit_attempts=3,
        auth_login_rate_limit_window_seconds=60,
    )
    async with auth_client(settings) as (_, client, _):
        for _ in range(3):
            failed = await client.post(
                "/api/auth/login",
                json={"username": "operator", "password": "wrong-password"},
            )
            assert failed.status_code == 401

        blocked = await client.post(
            "/api/auth/login",
            json={"username": "operator", "password": "wrong-password"},
        )
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1
        assert blocked.json()["detail"] == "Too many login attempts. Try again later."

        still_blocked = await client.post(
            "/api/auth/login",
            json={"username": "operator", "password": "correct horse battery"},
        )
        assert still_blocked.status_code == 429


async def test_general_rate_limit_applies_to_api_but_not_health(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        rate_limit_enabled=True,
        rate_limit_requests=2,
        rate_limit_window_seconds=60,
    )
    async with auth_client(settings) as (_, client, _):
        assert (await client.get("/api/stores")).status_code == 200
        assert (await client.get("/api/stores")).status_code == 200
        limited = await client.get("/api/stores")
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) >= 1
        assert limited.json()["detail"] == "Too many requests. Try again later."
        assert (await client.get("/api/health")).status_code == 200


def test_websocket_rate_limit_and_vnc_authentication(tmp_path: Path) -> None:
    rate_settings = make_settings(
        tmp_path / "rate",
        rate_limit_enabled=True,
        rate_limit_requests=1,
        rate_limit_window_seconds=60,
    )
    rate_app = create_app(settings=rate_settings, docker_backend=FakeDocker())
    with TestClient(rate_app) as client:
        assert client.get("/api/stores").status_code == 200
        with client.websocket_connect("/vnc/missing/websockify") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4429

    auth_tmp = tmp_path / "auth"
    auth_tmp.mkdir()
    settings = auth_settings(auth_tmp, rate_limit_enabled=False)
    app = create_app(settings=settings, docker_backend=FakeDocker())
    with TestClient(app) as client:
        with client.websocket_connect("/vnc/missing/websockify") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4401
            assert exc_info.value.reason == "Authentication required"

        login = client.post(
            "/api/auth/login",
            json={"username": "operator", "password": "correct horse battery"},
        )
        assert login.status_code == 200
        token = client.cookies.get(SESSION_COOKIE_NAME)
        assert token
        cookie_header = f"{SESSION_COOKIE_NAME}={token}"
        with client.websocket_connect(
            "/vnc/missing/websockify",
            headers={"cookie": cookie_header},
        ) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4404

        bearer = settings.auth_api_token.get_secret_value()
        with client.websocket_connect(
            "/vnc/missing/websockify",
            headers={"authorization": f"Bearer {bearer}"},
        ) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4404


async def test_security_headers_and_docs_csp(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with auth_client(settings) as (_, client, _):
        health = await client.get("/api/health")
        assert health.status_code == 200
        assert "server" not in health.headers
        assert health.headers["x-content-type-options"] == "nosniff"
        assert health.headers["x-frame-options"] == "DENY"
        assert health.headers["referrer-policy"] == "no-referrer"
        assert "camera=()" in health.headers["permissions-policy"]
        assert "clipboard-write=(self)" in health.headers["permissions-policy"]
        assert health.headers["cross-origin-opener-policy"] == "same-origin"
        assert health.headers["cross-origin-resource-policy"] == "same-origin"
        assert "default-src 'self'" in health.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in health.headers["content-security-policy"]
        assert health.headers["cache-control"] == "no-store"
        assert "strict-transport-security" not in health.headers

        stores = await client.get("/api/stores")
        assert stores.headers["cache-control"] == "no-store"

        docs = await client.get("/docs")
        assert docs.status_code == 200
        assert "'unsafe-inline'" in docs.headers["content-security-policy"]
        assert "cdn.jsdelivr.net" in docs.headers["content-security-policy"]


async def test_hsts_header_is_added_for_https_requests(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with auth_client(settings, base_url="https://test") as (_, client, _):
        response = await client.get("/api/health")
        assert response.status_code == 200
        assert response.headers["strict-transport-security"] == (
            "max-age=31536000; includeSubDomains"
        )


async def test_trusted_host_middleware_rejects_unknown_hosts(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, allowed_hosts="dew.example,localhost")
    async with auth_client(settings, base_url="http://dew.example") as (_, client, _):
        assert (await client.get("/api/health")).status_code == 200
        rejected = await client.get("/api/health", headers={"host": "evil.example"})
        assert rejected.status_code == 400
        assert rejected.headers["x-content-type-options"] == "nosniff"


SETUP = {"username": " me ", "password": "correct horse"}
CSRF = {CSRF_HEADER_DISPLAY: CSRF_HEADER_VALUE}


def browser_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, auth_enabled=True)


async def test_first_visit_creates_the_only_account(tmp_path: Path) -> None:
    async with auth_client(browser_settings(tmp_path)) as (_, client, _docker):
        status = (await client.get("/api/auth/status")).json()
        assert status["setup_needed"] is True
        assert status["authenticated"] is False
        assert (await client.get("/api/stores")).status_code == 401
        assert (await client.post("/api/auth/login", json=SETUP)).status_code == 401

        assert (await client.post("/api/auth/setup", json=SETUP)).status_code == 403
        short = {"username": "me", "password": "short"}
        response = await client.post("/api/auth/setup", json=short, headers=CSRF)
        assert response.status_code == 422

        response = await client.post("/api/auth/setup", json=SETUP, headers=CSRF)
        assert response.json()["authenticated"] is True
        assert response.json()["setup_needed"] is False
        assert response.json()["username"] == "me"
        assert (await client.get("/api/stores")).status_code == 200
        response = await client.post("/api/auth/setup", json=SETUP, headers=CSRF)
        assert response.status_code == 409

    async with auth_client(browser_settings(tmp_path)) as (_, client, _docker):
        assert (await client.get("/api/auth/status")).json()["setup_needed"] is False
        wrong = {"username": "me", "password": "wrong password"}
        assert (await client.post("/api/auth/login", json=wrong)).status_code == 401
        wrong = {"username": "you", "password": SETUP["password"]}
        assert (await client.post("/api/auth/login", json=wrong)).status_code == 401
        assert (await client.post("/api/auth/login", json=SETUP)).status_code == 200


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("http://127.0.0.1:8080", 200),
        ("http://[::1]:8080", 200),
        ("http://localhost:8080", 200),
        ("http://192.168.1.5:8080", 200),
        ("http://nas.local:8080", 200),
        ("https://dewcatcher.example.com", 403),
        ("http://8.8.8.8:8080", 403),
        ("http://[2606:4700::1]:8080", 403),
    ],
)
async def test_account_is_not_created_from_a_public_address(
    tmp_path: Path, address: str, expected: int
) -> None:
    async with auth_client(browser_settings(tmp_path), base_url=address) as (_, client, _docker):
        response = await client.post("/api/auth/setup", json=SETUP, headers=CSRF)
        assert response.status_code == expected
        needed = (await client.get("/api/auth/status")).json()["setup_needed"]
        assert needed is (expected != 200)


async def test_changing_the_password_signs_out_other_browsers(tmp_path: Path) -> None:
    async with auth_client(browser_settings(tmp_path)) as (app, client, _docker):
        await client.post("/api/auth/setup", json=SETUP, headers=CSRF)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
            assert (await other.post("/api/auth/login", json=SETUP)).status_code == 200
            change = {"current_password": "wrong", "new_password": "new password"}
            response = await client.post("/api/auth/password", json=change, headers=CSRF)
            assert response.status_code == 400
            change["current_password"] = SETUP["password"]
            response = await client.post("/api/auth/password", json=change, headers=CSRF)
            assert response.status_code == 200
            assert (await client.get("/api/stores")).status_code == 200
            assert (await other.get("/api/stores")).status_code == 401
            assert (await other.post("/api/auth/login", json=SETUP)).status_code == 401
            renewed = {"username": "me", "password": "new password"}
            assert (await other.post("/api/auth/login", json=renewed)).status_code == 200


async def test_a_password_in_env_needs_no_setup(tmp_path: Path) -> None:
    async with auth_client(auth_settings(tmp_path)) as (_, client, _docker):
        assert (await client.get("/api/auth/status")).json()["setup_needed"] is False
        response = await client.post("/api/auth/setup", json=SETUP, headers=CSRF)
        assert response.status_code == 409


async def test_reset_account_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = browser_settings(tmp_path)
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    async with auth_client(settings) as (_, client, _docker):
        await client.post("/api/auth/setup", json=SETUP, headers=CSRF)
        assert cli.main(["reset-account"]) == 0
        assert (await client.get("/api/stores")).status_code == 401
        assert (await client.get("/api/auth/status")).json()["setup_needed"] is True
