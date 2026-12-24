from __future__ import annotations

import base64
import json
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.main import create_app
from app.services.docker_client import DockerError
from tests.conftest import FakeDocker, Harness, make_settings

ACCOUNT = {
    "id": "acc_1",
    "platform": "twitch",
    "name": "Viewer",
    "enabled": True,
    "needs_login": False,
    "state": "idle",
}
RUNNER = {
    "account_id": "acc_1",
    "state": "watching",
    "channel": "streamer",
    "current": {
        "game": "Rust",
        "campaign_name": "Winter",
        "benefit_name": "Hat",
        "required_minutes": 60,
        "minutes": 12,
        "ends_at": None,
    },
}
GAME = {
    "id": "g1",
    "name": "Rust",
    "state": "live",
    "campaigns": [{"platform": "twitch", "name": "Winter", "ends_at": None}],
    "needs_link": [
        {"account_name": "Viewer", "url": "https://example.com/link"},
        {"account_name": "Other", "url": "javascript:alert(1)"},
    ],
}
CLAIM = {
    "account_name": "Viewer",
    "platform": "twitch",
    "game": "Rust",
    "benefit_name": "Hat",
    "code": "SECRET-CODE",
    "claimed_at": "2026-01-02T03:04:05Z",
}


class FakeGrub:
    """Enough of GrubDrops to check how Dewcatcher signs in and passes things on."""

    def __init__(self) -> None:
        self.password: str | None = None
        self.sessions: set[str] = set()
        self.down = False
        self.calls: list[tuple[str, str, Any]] = []
        self.answers: dict[tuple[str, str], tuple[int, Any]] = {
            ("GET", "/api/accounts"): (200, [ACCOUNT]),
            ("GET", "/api/runners"): (200, [RUNNER]),
            ("GET", "/api/games"): (200, {"games": [GAME]}),
            ("GET", "/api/claims"): (200, {"items": [CLAIM], "total": 1}),
            ("GET", "/api/notifications"): (200, {"items": [], "unread": 0}),
        }

    def notify(self, *items: dict[str, Any]) -> None:
        defaults = {"account_name": "Viewer", "title": "", "game": "", "link": ""}
        # Newest first, like the real one.
        feed = [defaults | item for item in reversed(items)]
        self.answers[("GET", "/api/notifications")] = (200, {"items": feed, "unread": 0})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        path = request.url.path
        if path == "/healthz":
            return httpx.Response(200, text="ok")
        session = request.headers.get("cookie", "").removeprefix("session=")
        authed = session in self.sessions
        if path == "/api/session":
            return httpx.Response(
                200,
                json={
                    "authed": authed,
                    "setup_needed": self.password is None,
                    "csrf_token": f"csrf-{session}" if authed else "csrf-anonymous",
                },
            )
        body = json.loads(request.content) if request.content else None
        if path in ("/api/setup", "/api/login"):
            if path == "/api/setup":
                assert body["password"] == body["confirm"]
                self.password = body["password"]
            elif body["password"] != self.password:
                return httpx.Response(401, json={"error": "unauthorized"})
            session = f"s{len(self.sessions) + len(self.calls)}"
            self.sessions.add(session)
            return httpx.Response(204, headers={"set-cookie": f"session={session}; Path=/"})
        if not authed:
            return httpx.Response(401, json={"error": "unauthorized"})
        if request.method != "GET" and request.headers["x-csrf-token"] != f"csrf-{session}":
            return httpx.Response(403, json={"error": "csrf"})
        self.calls.append((request.method, path, body))
        status_code, payload = self.answers.get((request.method, path), (204, None))
        if payload is None:
            return httpx.Response(status_code)
        return httpx.Response(status_code, json=payload)


@pytest.fixture
def grub() -> FakeGrub:
    return FakeGrub()


@pytest.fixture
async def miner(tmp_path: Path, grub: FakeGrub) -> AsyncIterator[Harness]:
    settings = make_settings(tmp_path)
    docker = FakeDocker()
    docker.mount_sources["/app/data"] = "/srv/dewcatcher/data"
    app = create_app(
        settings=settings,
        docker_backend=docker,
        miner_transport=httpx.MockTransport(grub.handle),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield Harness(app=app, client=client, docker=docker, settings=settings, tmp_path=tmp_path)


async def turn_on(miner: Harness) -> None:
    response = await miner.client.post("/api/miner/start")
    assert response.status_code == 204, response.text


@pytest.fixture
def sent(miner: Harness, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []

    async def notify(**message: Any) -> None:
        messages.append(message)

    monkeypatch.setattr(miner.app.state.miner_monitor._notifier, "notify", notify)
    return messages


async def test_is_off_until_turned_on(miner: Harness) -> None:
    page = (await miner.client.get("/api/miner")).json()
    assert page["status"] == "off"
    await miner.app.state.miner_monitor.check_miner()
    assert miner.docker.created == []
    response = await miner.client.post("/api/miner/games", json={"name": "Rust"})
    assert response.status_code == 503


async def test_turning_on_creates_a_locked_down_container(miner: Harness, grub: FakeGrub) -> None:
    await turn_on(miner)
    (created,) = miner.docker.created
    assert created["name"] == "dewcatcher-miner"
    assert created["host_data_path"] == "/srv/dewcatcher/data/miner"
    assert created["data_mount_path"] == "/data"
    assert created["run_as"]
    assert created["ports"] == []
    assert created["labels"]["dewcatcher.kind"] == "miner"
    assert (miner.settings.data_dir / "miner").is_dir()

    page = (await miner.client.get("/api/miner")).json()
    assert page["status"] == "running"
    assert page["accounts"][0]["state"] == "watching"
    assert page["accounts"][0]["current"]["minutes"] == 12
    assert [link["url"] for link in page["games"][0]["needs_link"]] == [
        "https://example.com/link",
        None,
    ]

    password_file = miner.settings.miner_password_path
    assert password_file.read_text() == grub.password
    assert stat.S_IMODE(password_file.stat().st_mode) == 0o600


async def test_codes_are_hidden_without_sign_in(miner: Harness) -> None:
    await turn_on(miner)
    response = await miner.client.get("/api/miner")
    assert response.json()["drops"][0]["has_code"] is True
    assert "SECRET-CODE" not in response.text
    page = await miner.app.state.miner.describe(show_codes=True)
    assert page["drops"][0]["code"] == "SECRET-CODE"


async def test_signs_in_again_when_the_session_is_gone(miner: Harness, grub: FakeGrub) -> None:
    await turn_on(miner)
    await miner.client.get("/api/miner")
    grub.sessions.clear()
    response = await miner.client.put("/api/miner/games", json={"ids": ["g2", "g1"]})
    assert response.status_code == 204
    assert grub.calls[-1] == ("PUT", "/api/games", {"ids": ["g2", "g1"]})


async def test_explains_a_different_password(miner: Harness, grub: FakeGrub) -> None:
    grub.password = "from another installation"
    await turn_on(miner)
    page = (await miner.client.get("/api/miner")).json()
    assert page["status"] == "failed"
    assert "miner-password" in page["error"]


async def test_turning_off_stops_it_for_good(miner: Harness) -> None:
    await turn_on(miner)
    assert (await miner.client.post("/api/miner/stop")).status_code == 204
    await miner.app.state.miner_monitor.check_miner()
    info = miner.docker.inspect_container("dewcatcher-miner")
    assert info is not None and not info.running


async def test_new_settings_replace_the_container(miner: Harness) -> None:
    await turn_on(miner)
    service = miner.app.state.miner
    await service.ensure_running()
    assert len(miner.docker.created) == 1
    service._base = service._base.model_copy(update={"miner_image": "grub:next"})
    miner.docker.ensure_image_error = DockerError("no internet")
    with pytest.raises(DockerError):
        await service.ensure_running()
    assert miner.docker.removed == []
    miner.docker.ensure_image_error = None
    await service.ensure_running()
    assert [item["image"] for item in miner.docker.created][-1] == "grub:next"
    assert len(miner.docker.removed) == 1


async def test_twitch_code_for_a_new_account(miner: Harness, grub: FakeGrub) -> None:
    await turn_on(miner)
    code = {
        "user_code": "ABCDEFGH",
        "verification_url": "https://www.twitch.tv/activate",
        "expires_at": "2026-01-02T03:04:05Z",
    }
    grub.answers[("POST", "/api/accounts")] = (201, {"id": "acc_2"})
    grub.answers[("POST", "/api/accounts/acc_2/twitch/device")] = (200, code)
    grub.answers[("GET", "/api/accounts/acc_2/twitch/device")] = (200, {"status": "pending"})
    response = await miner.client.post("/api/miner/twitch/code", json={})
    assert response.json() == {"account_id": "acc_2", **code}
    response = await miner.client.get("/api/miner/twitch/code/acc_2")
    assert response.json() == {"status": "pending"}

    # Twitch refusing must not leave an empty account behind.
    grub.answers[("POST", "/api/accounts/acc_2/twitch/device")] = (502, {"error": "upstream"})
    response = await miner.client.post("/api/miner/twitch/code", json={})
    assert response.status_code == 502
    assert grub.calls[-1][:2] == ("DELETE", "/api/accounts/acc_2")


async def test_imports_and_their_errors(miner: Harness, grub: FakeGrub) -> None:
    await turn_on(miner)
    jar = base64.b64encode(b"jar").decode()
    grub.answers[("POST", "/api/login/twitch/android")] = (400, {"error": "tdm_no_token"})
    response = await miner.client.post("/api/miner/twitch/import", json={"cookies_jar": jar})
    assert response.status_code == 400
    assert "cookies.jar" in response.json()["detail"]
    response = await miner.client.post("/api/miner/twitch/import", json={"cookies_jar": "%%"})
    assert response.status_code == 400

    grub.answers[("POST", "/api/accounts/acc_1/kick/session")] = (200, {"verified": True})
    response = await miner.client.post(
        "/api/miner/kick/cookies", json={"cookies_txt": "cookie", "account_id": "acc_1"}
    )
    assert response.json() == {"verified": True}


async def test_account_ids_cannot_change_the_path(miner: Harness, grub: FakeGrub) -> None:
    await turn_on(miner)
    before = list(grub.calls)
    response = await miner.client.delete("/api/miner/accounts/a%3Fb")
    assert response.status_code == 422
    assert grub.calls == before


async def test_unexpected_answers_do_not_break_the_page(miner: Harness, grub: FakeGrub) -> None:
    await turn_on(miner)
    grub.answers[("GET", "/api/games")] = (200, {"other": []})
    response = await miner.client.get("/api/miner")
    assert response.status_code == 200
    assert response.json()["status"] == "failed"


async def test_alerts_once_when_down_and_once_when_back(
    miner: Harness, grub: FakeGrub, sent: list[dict[str, Any]]
) -> None:
    await turn_on(miner)
    monitor = miner.app.state.miner_monitor
    grub.down = True
    for _ in range(5):
        await monitor.check_miner()
    assert [item["title"] for item in sent] == ["Drops miner stopped working"]
    grub.down = False
    await monitor.check_miner()
    await monitor.check_miner()
    assert [item["event"] for item in sent] == ["miner_down", "miner_down"]


async def test_a_short_outage_stays_quiet(
    miner: Harness, grub: FakeGrub, sent: list[dict[str, Any]]
) -> None:
    await turn_on(miner)
    monitor = miner.app.state.miner_monitor
    grub.down = True
    await monitor.check_miner()
    grub.down = False
    await monitor.check_miner()
    assert sent == []


async def test_forwards_only_new_miner_notifications(
    miner: Harness, grub: FakeGrub, sent: list[dict[str, Any]]
) -> None:
    await turn_on(miner)
    monitor = miner.app.state.miner_monitor
    old = {"id": 1, "kind": "claim", "title": "Old", "game": "Rust"}
    grub.notify(old)
    await monitor.check_miner()
    assert sent == []

    grub.notify(
        old,
        {"id": 2, "kind": "claim", "title": "Hat", "game": "Rust"},
        {"id": 3, "kind": "claim", "title": "Boots", "game": "Rust"},
        {"id": 4, "kind": "auth"},
        {"id": 5, "kind": "auth_ok"},
    )
    await monitor.check_miner()
    await monitor.check_miner()
    assert [(item["event"], item["message"]) for item in sent] == [
        ("drops", "• Hat (Rust)\n• Boots (Rust)"),
        ("miner_login", "• Sign in again: Viewer"),
    ]

    # Replaced data starts counting from one again.
    grub.notify({"id": 1, "kind": "claim", "title": "Other", "game": "Rust"})
    await monitor.check_miner()
    assert len(sent) == 2


async def test_alerts_when_a_drop_worker_fails(
    miner: Harness, sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = miner.app.state.miner_monitor
    worker = {"id": "w", "name": "Old miner", "status": "failed", "last_error": "exit 1"}

    async def list_workers() -> list[dict[str, Any]]:
        return [dict(worker)]

    monkeypatch.setattr(monitor._drop_workers, "list_workers", list_workers)
    await monitor.check_workers()
    assert sent == []
    worker["status"] = "running"
    await monitor.check_workers()
    worker["status"] = "failed"
    await monitor.check_workers()
    await monitor.check_workers()
    assert [item["title"] for item in sent] == ["Old miner stopped working"]
