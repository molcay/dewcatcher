from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.db import Database, utc_now_iso
from app.main import create_app
from app.services.docker_client import DockerError
from tests.conftest import (
    FakeDocker,
    Harness,
    make_settings,
    wait_for_run,
    wait_for_unlock,
    wait_until,
)


async def set_expired(db: Database, session_id: str) -> None:
    async with db.connect() as conn:
        await conn.execute(
            "UPDATE auth_sessions SET expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00.000Z", session_id),
        )
        await conn.commit()


async def set_needs_auth(db: Database, store_id: str, value: int = 1) -> None:
    async with db.connect() as conn:
        await conn.execute(
            "UPDATE stores SET needs_auth = ? WHERE id = ?",
            (value, store_id),
        )
        await conn.commit()


async def fetch_session_row(db: Database, session_id: str) -> dict[str, Any]:
    async with db.connect() as conn:
        cursor = await conn.execute("SELECT * FROM auth_sessions WHERE id = ?", (session_id,))
        row = await cursor.fetchone()
        await cursor.close()
    assert row is not None
    return dict(row)


async def fetch_store(db: Database, store_id: str) -> dict[str, Any]:
    async with db.connect() as conn:
        cursor = await conn.execute("SELECT * FROM stores WHERE id = ?", (store_id,))
        row = await cursor.fetchone()
        await cursor.close()
    assert row is not None
    return dict(row)


async def test_login_session_creates_container_profile_env_and_holds_lock(
    harness: Harness,
) -> None:
    harness.settings.fgc_env_file.write_text(
        "\n".join(
            [
                "STEAM_USERNAME=alice",
                "STEAM_PASSWORD=secret",
                "DISCORD_WEBHOOK=https://discord.example/secret",
                "VNC_PASSWORD=attacker",
                "STORES=epic",
                "TZ=Europe/Warsaw",
            ]
        ),
        encoding="utf-8",
    )

    response = await harness.client.post("/api/stores/steam/login")
    assert response.status_code == 201
    session = response.json()
    session_id = session["id"]
    assert session["store_id"] == "steam"
    assert session["status"] == "active"
    assert session["container_id"] == "cid-000001"
    assert session["websockify_path"] == f"/vnc/{session_id}/websockify"
    assert session["closed_at"] is None
    assert session["expires_at"] > session["created_at"]
    assert session["vnc_password"]
    assert len(session["vnc_password"]) >= 12
    assert session["vnc_password"] != "attacker"
    assert harness.app.state.locks.is_locked("steam")
    assert harness.app.state.auth_sessions.reaper_running

    created = harness.docker.created[0]
    assert created["name"] == f"dewcatcher-fgc-login-{session_id}"
    assert created["image"] == harness.settings.fgc_image
    assert created["host_data_path"] == harness.settings.host_fgc_data_path
    assert created["data_mount_path"] == "/fgc/data"
    assert created["network"] == "dewcatcher_net"
    assert created["tty"] is True
    assert created["init"] is False
    assert created["shm_size"] is None
    assert created["stop_timeout"] == 10
    assert created["labels"] == {
        "dewcatcher.managed": "true",
        "dewcatcher.kind": "login",
        "dewcatcher.session_id": session_id,
        "dewcatcher.store_id": "steam",
    }

    command = created["command"]
    assert command[0:2] == ["bash", "-c"]
    assert command[3] == "dewcatcher-login"
    assert command[4] == "/fgc/data/browser/steam"
    assert command[5] == "https://store.steampowered.com/login/"
    script = command[2]
    assert "trap flush_and_exit TERM INT" in script
    # SIGTERM would lose the newest cookies, and with them the login.
    assert 'kill -HUP "$CHROME_PID"' in script
    assert "kill -TERM" not in script
    assert 'rm -f "$PROFILE/SingletonLock"' in script
    assert '--user-data-dir="$PROFILE"' in script

    env = created["environment"]
    assert env["STEAM_USERNAME"] == "alice"
    assert env["STEAM_PASSWORD"] == "secret"
    assert env["TZ"] == "Europe/Warsaw"
    assert env["VNC_PASSWORD"] == session["vnc_password"]
    assert "DISCORD_WEBHOOK" not in env
    assert "STORES" not in env

    assert harness.docker.probed == [("172.30.0.1", 7080, 0.5)]
    assert harness.docker.started == ["cid-000001"]
    assert harness.docker.removed == []

    row = await fetch_session_row(harness.app.state.db, session_id)
    assert "vnc_password" not in row
    assert row["status"] == "active"

    fetched = await harness.client.get(f"/api/auth-sessions/{session_id}")
    assert fetched.status_code == 200
    assert fetched.json()["vnc_password"] == session["vnc_password"]

    busy_login = await harness.client.post("/api/stores/steam/login")
    assert busy_login.status_code == 409
    assert "Steam" in busy_login.json()["detail"]

    # Another store can start its own login with the screen size of the window.
    fab_response = await harness.client.post(
        "/api/stores/fab/login", json={"width": 1600, "height": 900}
    )
    assert fab_response.status_code == 201
    fab_session = fab_response.json()
    fab_created = harness.docker.created[1]
    assert fab_created["command"][4] == "/fgc/data/browser/epic"
    assert fab_created["command"][5] == "https://www.fab.com/login"
    assert fab_session["vnc_password"] != session["vnc_password"]
    assert fab_created["environment"]["WIDTH"] == "1600"
    assert fab_created["environment"]["HEIGHT"] == "900"
    assert harness.app.state.locks.is_locked("fab")

    # Fab uses Epic's browser profile, so Epic has to wait.
    busy_epic = await harness.client.post("/api/stores/epic/login")
    assert busy_epic.status_code == 409
    too_small = await harness.client.post(
        "/api/stores/gog/login", json={"width": 10, "height": 900}
    )
    assert too_small.status_code == 422


async def test_run_waits_for_an_open_login_and_doubles_as_its_check(harness: Harness) -> None:
    client = harness.client
    session = (await client.post("/api/stores/epic/login")).json()
    queued = (await client.post("/api/runs", json={"store_ids": ["steam", "fab", "epic"]})).json()
    await asyncio.sleep(0.05)
    assert (await client.get(f"/api/runs/{queued['id']}")).json()["status"] == "queued"
    assert len(harness.docker.created) == 1

    closed = await client.delete(f"/api/auth-sessions/{session['id']}")
    assert closed.json()["verification_run_id"] == queued["id"]
    assert (await wait_for_run(client, queued["id"]))["status"] == "succeeded"
    assert len(harness.docker.created) == 2


async def test_login_session_not_found_and_busy_validation(harness: Harness) -> None:
    missing = await harness.client.post("/api/stores/nope/login")
    assert missing.status_code == 404
    assert (await harness.client.get("/api/auth-sessions/missing")).status_code == 404
    assert (await harness.client.delete("/api/auth-sessions/missing")).status_code == 404


async def test_login_session_list_filters_and_pagination(harness: Harness) -> None:
    first = (await harness.client.post("/api/stores/steam/login")).json()
    second = (await harness.client.post("/api/stores/epic/login")).json()

    listing = await harness.client.get("/api/auth-sessions")
    assert listing.status_code == 200
    payload = listing.json()
    assert set(payload) == {"items", "total", "limit", "offset"}
    assert payload["total"] == 2
    assert payload["limit"] == 50
    assert payload["offset"] == 0
    assert {item["id"] for item in payload["items"]} == {first["id"], second["id"]}
    assert all(item["vnc_password"] for item in payload["items"])

    page = await harness.client.get("/api/auth-sessions", params={"limit": 1, "offset": 1})
    assert page.status_code == 200
    assert page.json()["total"] == 2
    assert len(page.json()["items"]) == 1

    by_store = await harness.client.get("/api/auth-sessions", params={"store_id": "steam"})
    assert by_store.json()["total"] == 1
    assert by_store.json()["items"][0]["id"] == first["id"]

    active = await harness.client.get("/api/auth-sessions", params={"status": "active"})
    assert active.json()["total"] == 2
    closed = await harness.client.get("/api/auth-sessions", params={"status": "closed"})
    assert closed.json()["total"] == 0
    invalid = await harness.client.get("/api/auth-sessions", params={"status": "bogus"})
    assert invalid.status_code == 422


async def test_close_session_flushes_removes_clears_auth_and_triggers_post_login(
    harness: Harness,
) -> None:
    created = (await harness.client.post("/api/stores/steam/login")).json()
    session_id = created["id"]
    container_id = created["container_id"]
    await set_needs_auth(harness.app.state.db, "steam", 1)

    response = await harness.client.delete(f"/api/auth-sessions/{session_id}")
    assert response.status_code == 200
    closed = response.json()
    assert closed["status"] == "closed"
    assert closed["closed_at"] is not None
    assert closed["vnc_password"] is None
    assert closed["verification_run_id"]

    assert harness.docker.stopped == [{"container_id": container_id, "timeout": 10}]
    assert container_id in harness.docker.removed
    assert (await fetch_store(harness.app.state.db, "steam"))["needs_auth"] == 0

    run_id = closed["verification_run_id"]
    run = await wait_for_run(harness.client, run_id)
    await wait_for_unlock(harness.app, "steam")
    assert [store["store_id"] for store in run["stores"]] == ["steam"]
    assert run["trigger"] == "post_login"
    assert run["status"] == "succeeded"

    fetched = await harness.client.get(f"/api/auth-sessions/{session_id}")
    assert fetched.json()["status"] == "closed"
    assert fetched.json()["vnc_password"] is None

    runs = await harness.client.get("/api/runs")
    assert runs.json()["total"] == 1
    repeated = await harness.client.delete(f"/api/auth-sessions/{session_id}")
    assert repeated.status_code == 200
    assert repeated.json()["verification_run_id"] is None
    assert (await harness.client.get("/api/runs")).json()["total"] == 1
    assert harness.docker.stopped == [{"container_id": container_id, "timeout": 10}]


async def test_close_session_failure_marks_failed_and_keeps_auth_flag(
    harness: Harness,
) -> None:
    created = (await harness.client.post("/api/stores/steam/login")).json()
    session_id = created["id"]
    container_id = created["container_id"]
    await set_needs_auth(harness.app.state.db, "steam", 1)
    harness.docker.stop_error = RuntimeError("stop failed")

    response = await harness.client.delete(f"/api/auth-sessions/{session_id}")
    assert response.status_code == 502
    assert "stop failed" in response.json()["detail"]

    fetched = await harness.client.get(f"/api/auth-sessions/{session_id}")
    assert fetched.json()["status"] == "failed"
    assert fetched.json()["closed_at"] is not None
    assert fetched.json()["vnc_password"] is None
    assert container_id in harness.docker.removed
    assert (await fetch_store(harness.app.state.db, "steam"))["needs_auth"] == 1
    assert (await harness.client.get("/api/runs")).json()["total"] == 0
    assert not harness.app.state.locks.is_locked("steam")


async def test_expired_session_is_reaped_without_clearing_needs_auth_or_running(
    harness: Harness,
) -> None:
    created = (await harness.client.post("/api/stores/steam/login")).json()
    session_id = created["id"]
    container_id = created["container_id"]
    await set_needs_auth(harness.app.state.db, "steam", 1)
    await set_expired(harness.app.state.db, session_id)

    reaped = await harness.app.state.auth_sessions.reap_expired()
    assert reaped == [session_id]
    assert await harness.app.state.auth_sessions.reap_expired() == []

    fetched = await harness.client.get(f"/api/auth-sessions/{session_id}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "expired"
    assert fetched.json()["closed_at"] is not None
    assert fetched.json()["vnc_password"] is None

    assert harness.docker.stopped == [{"container_id": container_id, "timeout": 10}]
    assert container_id in harness.docker.removed
    assert (await fetch_store(harness.app.state.db, "steam"))["needs_auth"] == 1
    assert (await harness.client.get("/api/runs")).json()["total"] == 0
    assert not harness.app.state.locks.is_locked("steam")


async def test_reaper_background_loop_expires_sessions(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, auth_session_reap_interval_seconds=0.01)
    fake_docker = FakeDocker()
    app = create_app(settings=settings, docker_backend=fake_docker)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            created = (await client.post("/api/stores/steam/login")).json()
            session_id = created["id"]
            await set_expired(app.state.db, session_id)
            await wait_until(
                lambda: not app.state.locks.is_locked("steam"),
                message="reaper did not release the store lock",
            )
            session = (await client.get(f"/api/auth-sessions/{session_id}")).json()
            assert session["status"] == "expired"
            assert session["vnc_password"] is None
    assert fake_docker.stopped == [{"container_id": created["container_id"], "timeout": 10}]


async def test_login_startup_failure_releases_lock_and_removes_container(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, fgc_login_ready_timeout_seconds=0.05)
    fake_docker = FakeDocker()
    fake_docker.probe_ready = False
    app = create_app(settings=settings, docker_backend=fake_docker)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/api/stores/steam/login")
            assert response.status_code == 502
            assert "did not become ready" in response.json()["detail"]
            assert not app.state.locks.is_locked("steam")
            assert fake_docker.removed == ["cid-000001"]
            sessions = (await client.get("/api/auth-sessions")).json()
            assert sessions["total"] == 1
            session = sessions["items"][0]
            assert session["status"] == "failed"
            assert session["closed_at"] is not None
            assert session["vnc_password"] is None


async def test_login_docker_create_failure_returns_503_and_marks_failed(
    harness: Harness,
) -> None:
    harness.docker.create_error = DockerError("cannot create login container")
    response = await harness.client.post("/api/stores/steam/login")
    assert response.status_code == 503
    assert "cannot create login container" in response.json()["detail"]
    assert not harness.app.state.locks.is_locked("steam")
    sessions = (await harness.client.get("/api/auth-sessions")).json()
    assert sessions["total"] == 1
    assert sessions["items"][0]["status"] == "failed"
    assert sessions["items"][0]["vnc_password"] is None
    assert harness.docker.removed == []


async def test_shutdown_closes_active_login_sessions(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    fake_docker = FakeDocker()
    app = create_app(settings=settings, docker_backend=fake_docker)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            created = (await client.post("/api/stores/steam/login")).json()
            session_id = created["id"]
    assert fake_docker.stopped == [{"container_id": created["container_id"], "timeout": 10}]
    assert created["container_id"] in fake_docker.removed
    db = Database(settings.db_path)
    row = await fetch_session_row(db, session_id)
    assert row["status"] == "failed"
    assert row["closed_at"] is not None


async def test_reconcile_on_startup_marks_login_sessions_failed_and_cleans_containers(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, reconcile_on_startup=True)
    settings.ensure_directories()
    db = Database(settings.db_path)
    await db.initialize()
    now = utc_now_iso()
    async with db.connect() as conn:
        await conn.execute(
            """
            INSERT INTO auth_sessions
                (id, store_id, container_id, status, created_at, expires_at, closed_at)
            VALUES ('stale-session', 'steam', 'cid-stale', 'active', ?, ?, NULL)
            """,
            (now, "2999-01-01T00:00:00.000Z"),
        )
        await conn.execute(
            """
            INSERT INTO auth_sessions
                (id, store_id, container_id, status, created_at, expires_at, closed_at)
            VALUES ('done-session', 'epic', 'cid-done', 'closed', ?, ?, ?)
            """,
            (now, now, now),
        )
        await conn.commit()

    fake_docker = FakeDocker()
    fake_docker.cleanup_returns = ["cid-orphan"]
    app = create_app(settings=settings, docker_backend=fake_docker)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            stale = await client.get("/api/auth-sessions/stale-session")
            assert stale.json()["status"] == "failed"
            assert stale.json()["closed_at"] is not None
            done = await client.get("/api/auth-sessions/done-session")
            assert done.json()["status"] == "closed"
            assert {"dewcatcher.managed": "true", "dewcatcher.kind": "login"} in (
                fake_docker.cleaned_labels
            )


@pytest.mark.parametrize(
    ("vnc_password", "expected_len"),
    [("short", 5), ("", 0)],
)
def test_build_login_env_keeps_password_separate(vnc_password: str, expected_len: int) -> None:
    from app.config import build_login_env

    env = build_login_env(
        {"VNC_PASSWORD": "ignored", "STEAM_USERNAME": "alice"},
        vnc_password=vnc_password,
    )
    assert env["VNC_PASSWORD"] == vnc_password
    assert env["STEAM_USERNAME"] == "alice"
    assert len(env["VNC_PASSWORD"]) == expected_len
