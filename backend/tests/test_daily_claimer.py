from __future__ import annotations

import asyncio
import json
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import daily_claimer
from app.services.docker_client import DockerError
from tests.conftest import FakeDocker, Harness, make_settings, wait_until
from tests.test_vnc_proxy import FakeUpstream

PATH = "/api/daily-claims"
NAME = "dewcatcher-daily-claimer"
SITE = {
    "name": "Forum",
    "address": "https://forum.example/",
    "button_kind": "text",
    "button": "Claim",
    "claimed_texts": "You received *",
    "already_claimed_texts": "",
    "signed_out_texts": "Please log in",
    "extra_button": "",
}
CLAIM = {
    "id": "c1",
    "account_id": "alice",
    "result": "claimed",
    "message": "You received 10 points",
    "started_at": "2027-01-01T09:00:00.000Z",
    "ended_at": "2027-01-01T09:00:05.000Z",
    "scheduled_for": "2027-01-01",
    "has_screenshot": True,
}
STATE = {
    "sites": [
        {
            "id": "s1",
            **SITE,
            "created_at": "2027-01-01T08:00:00.000Z",
            "accounts": [
                {
                    "id": "alice",
                    "site_id": "s1",
                    "label": "Alice",
                    "enabled": True,
                    "sign_in": "saved",
                    "last_claim": CLAIM,
                }
            ],
        }
    ],
    "busy": None,
    "sign_in": None,
    "schedule": {"enabled": False},
    "discord": {"enabled": False, "problem": ""},
    "vpn": False,
    "connected": True,
}
SIGN_IN = {
    "id": "w1",
    "account_id": "alice",
    "expires_at": "2027-01-02T09:30:00.000Z",
    "status": "open",
    "outcome": None,
}


def run_account(label: str, result: str | None, started_at: str | None, message: str = "") -> dict:
    return {
        "account_id": label.lower(),
        "site": "Forum",
        "label": label,
        "status": "finished",
        "result": result,
        "message": message,
        "started_at": started_at,
        "ended_at": started_at,
    }


class FakeDailyClaimer:
    """Enough of Daily Claimer to check how Dewcatcher signs in and passes things on."""

    def __init__(self) -> None:
        self.down = False
        self.account: dict[str, str] | None = None
        self.sessions: set[str] = set()
        self.tokens: list[str] = []
        self.calls: list[tuple[str, str, Any]] = []
        self.run_status = "finished"
        self.run_accounts: list[dict[str, Any]] = []
        self.answers: dict[tuple[str, str], tuple[int, Any]] = {
            ("GET", "/api/state"): (200, STATE),
            ("POST", "/run"): (202, {"id": "run1"}),
            ("POST", "/api/accounts/alice/sign-in"): (201, SIGN_IN),
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else None
        if path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/api/auth/status":
            return httpx.Response(200, json={"username": None, "setup_needed": not self.account})
        if method != "GET" and path.startswith("/api/"):
            assert request.headers["x-daily-claimer"] == "1"
        if path in ("/api/auth/setup", "/api/auth/login"):
            if path == "/api/auth/setup":
                self.account = body
            elif body != self.account:
                return httpx.Response(401, json={"detail": "That name and password don't match."})
            session = f"s{len(self.tokens)}-{len(self.calls)}"
            self.sessions.add(session)
            return httpx.Response(200, json={}, headers={"set-cookie": f"dc={session}; Path=/"})
        if path.startswith("/api/"):
            authed = request.headers.get("cookie", "").removeprefix("dc=") in self.sessions
        else:
            authed = request.headers["authorization"] == f"Bearer {(self.tokens or [''])[-1]}"
        if not authed:
            return httpx.Response(401, json={"detail": "Please sign in."})
        if path == "/api/connection":
            self.tokens.append(f"token{len(self.tokens)}")
            return httpx.Response(201, json={"token": self.tokens[-1]})
        self.calls.append((method, path, body))
        if path == "/runs/run1":
            return httpx.Response(
                200,
                json={
                    "id": "run1",
                    "started_at": "2027-01-02T09:00:00.000Z",
                    "ended_at": None,
                    "status": self.run_status,
                    "accounts": self.run_accounts,
                },
            )
        status_code, payload = self.answers.get((method, path), (204, None))
        if isinstance(payload, bytes):
            return httpx.Response(status_code, content=payload)
        return httpx.Response(status_code, json=payload) if payload else httpx.Response(status_code)


@pytest.fixture
def remote() -> FakeDailyClaimer:
    return FakeDailyClaimer()


@pytest.fixture
async def daily(tmp_path: Path, remote: FakeDailyClaimer) -> AsyncIterator[Harness]:
    settings = make_settings(tmp_path, daily_claimer_image="registry.example/daily-claimer:0.1")
    docker = FakeDocker()
    docker.mount_sources["/app/data"] = "/srv/dewcatcher/data"
    app = create_app(
        settings=settings,
        docker_backend=docker,
        daily_claimer_transport=httpx.MockTransport(remote.handle),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield Harness(app=app, client=client, docker=docker, settings=settings, tmp_path=tmp_path)


async def turn_on(daily: Harness) -> None:
    response = await daily.client.post(f"{PATH}/start")
    assert response.status_code == 204, response.text


@pytest.fixture
def sent(daily: Harness, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []

    async def notify(**message: Any) -> None:
        messages.append(message)

    monkeypatch.setattr(daily.app.state.notifier, "notify", notify)
    monkeypatch.setattr(daily_claimer, "RETRY_SECONDS", 0)
    monkeypatch.setattr(daily_claimer, "RUN_CHECK_SECONDS", 0.01)
    return messages


async def run_schedule(daily: Harness) -> None:
    service = daily.app.state.daily_claimer
    service.start_scheduled()
    await service._run_task


async def test_needs_an_image(harness: Harness) -> None:
    assert (await harness.client.get(PATH)).json()["status"] == "no_image"
    response = await harness.client.post(f"{PATH}/start")
    assert response.status_code == 409
    assert "DAILY_CLAIMER_IMAGE" in response.json()["detail"]


async def test_is_off_until_turned_on(daily: Harness) -> None:
    assert (await daily.client.get(PATH)).json()["status"] == "off"
    service = daily.app.state.daily_claimer
    await service.check()
    service.start_scheduled()
    assert service._run_task is None
    assert daily.docker.created == []
    assert (await daily.client.post(f"{PATH}/run")).status_code == 503


async def test_turning_on_pulls_and_starts_it(daily: Harness, remote: FakeDailyClaimer) -> None:
    await turn_on(daily)
    assert daily.docker.pulled == ["registry.example/daily-claimer:0.1"]
    (created,) = daily.docker.created
    assert created["name"] == NAME
    assert created["host_data_path"] == "/srv/dewcatcher/data/daily-claimer"
    assert created["data_mount_path"] == "/data"
    assert created["run_as"]
    assert created["ports"] == []
    assert created["init"] is True
    assert created["stop_timeout"] == 30
    assert created["environment"] == {"BROWSER_PROXY": ""}
    # Without this, its browser can't use its own sandbox.
    allowed = json.loads(created["seccomp_profile"])
    assert allowed["defaultAction"] == "SCMP_ACT_ERRNO"

    response = await daily.client.get(PATH)
    page = response.json()
    assert page["status"] == "running"
    assert page["sites"][0]["accounts"][0]["last_claim"]["result"] == "claimed"
    account_file = daily.settings.daily_claimer_account_path
    assert remote.account is not None
    assert account_file.read_text() == ":".join(remote.account.values())
    assert stat.S_IMODE(account_file.stat().st_mode) == 0o600
    assert remote.account["password"] not in response.text
    # Dewcatcher sends the messages.
    assert ("DELETE", "/api/discord", None) in remote.calls


async def test_turning_off_stops_it_for_good(daily: Harness) -> None:
    await turn_on(daily)
    assert (await daily.client.post(f"{PATH}/stop")).status_code == 204
    await daily.app.state.daily_claimer.check()
    info = daily.docker.inspect_container(NAME)
    assert info is not None and not info.running
    assert daily.docker.stopped[-1]["timeout"] == 30


async def test_a_new_image_replaces_the_container(daily: Harness) -> None:
    await turn_on(daily)
    service = daily.app.state.daily_claimer
    await service.ensure_running()
    assert len(daily.docker.created) == 1
    service._base = service._base.model_copy(update={"daily_claimer_image": "daily:0.2"})
    daily.docker.ensure_image_error = DockerError("no internet")
    with pytest.raises(DockerError):
        await service.ensure_running()
    assert daily.docker.removed == []
    daily.docker.ensure_image_error = None
    await service.ensure_running()
    assert daily.docker.created[-1]["image"] == "daily:0.2"


async def test_signs_in_again_when_the_session_is_gone(
    daily: Harness, remote: FakeDailyClaimer
) -> None:
    await turn_on(daily)
    await daily.client.get(PATH)
    remote.sessions.clear()
    remote.tokens.append("replaced elsewhere")
    pages = await asyncio.gather(*(daily.client.get(PATH) for _ in range(3)))
    assert [page.json()["status"] for page in pages] == ["running"] * 3
    # Signed in once more, not once for every request.
    assert len(remote.tokens) == 3
    assert (await daily.client.post(f"{PATH}/run")).status_code == 204


async def test_explains_a_different_account(daily: Harness, remote: FakeDailyClaimer) -> None:
    remote.account = {"username": "me", "password": "from another installation"}
    await turn_on(daily)
    page = (await daily.client.get(PATH)).json()
    assert page["status"] == "failed"
    assert "daily-claimer-account" in page["error"]
    daily.settings.daily_claimer_account_path.write_text("me:from another installation\n")
    assert (await daily.client.get(PATH)).json()["status"] == "running"


async def test_unexpected_answers_do_not_break_the_page(
    daily: Harness, remote: FakeDailyClaimer
) -> None:
    await turn_on(daily)
    remote.answers[("GET", "/api/state")] = (200, {"sites": [{"id": 1}]})
    assert (await daily.client.get(PATH)).json()["status"] == "failed"
    remote.down = True
    assert (await daily.client.get(PATH)).json()["status"] == "unavailable"


async def test_passes_changes_on(daily: Harness, remote: FakeDailyClaimer) -> None:
    await turn_on(daily)
    await daily.client.get(PATH)
    remote.calls.clear()
    change = {"label": "Main", "enabled": False}
    for method, path, body, sent_to in (
        ("POST", "/sites", SITE, "/api/sites"),
        ("PUT", "/sites/s1", SITE, "/api/sites/s1"),
        ("DELETE", "/sites/s1", None, "/api/sites/s1"),
        ("POST", "/sites/s1/accounts", {"label": "Bob"}, "/api/sites/s1/accounts"),
        ("PUT", "/accounts/alice", change, "/api/accounts/alice"),
        ("DELETE", "/accounts/alice", None, "/api/accounts/alice"),
        ("POST", "/accounts/alice/claim", None, "/api/accounts/alice/claim"),
        ("POST", "/sign-ins/w1/done", None, "/api/sign-ins/w1/done"),
    ):
        response = await daily.client.request(method, f"{PATH}{path}", json=body)
        assert response.status_code == 204, response.text
        assert remote.calls.pop() == (method, sent_to, body)

    remote.answers[("POST", "/api/sites")] = (422, {"detail": "A text needs more than just *"})
    response = await daily.client.post(f"{PATH}/sites", json=SITE)
    assert (response.status_code, response.json()["detail"]) == (
        422,
        "A text needs more than just *",
    )
    before = list(remote.calls)
    assert (await daily.client.delete(f"{PATH}/accounts/a%3Fb")).status_code == 422
    assert remote.calls == before


async def test_history_and_screenshot(daily: Harness, remote: FakeDailyClaimer) -> None:
    await turn_on(daily)
    remote.answers[("GET", "/api/accounts/alice/claims")] = (200, {"claims": [CLAIM], "more": True})
    remote.answers[("GET", "/api/claims/c1/screenshot")] = (200, b"PNG")
    page = (await daily.client.get(f"{PATH}/accounts/alice/claims?skip=50")).json()
    assert page["more"] and page["claims"][0]["id"] == "c1"
    response = await daily.client.get(f"{PATH}/claims/c1/screenshot")
    assert (response.content, response.headers["content-type"]) == (b"PNG", "image/png")
    assert response.headers["cache-control"] == "no-store"


async def test_claims_all_and_shows_the_run(daily: Harness, remote: FakeDailyClaimer) -> None:
    await turn_on(daily)
    remote.run_status = "running"
    remote.run_accounts = [run_account("Alice", None, None) | {"status": "waiting"}]
    assert (await daily.client.post(f"{PATH}/run")).status_code == 204
    assert ("POST", "/run", {"manual": True}) in remote.calls
    page = (await daily.client.get(PATH)).json()
    assert (page["run_active"], page["waiting"]) == (True, ["alice"])
    remote.run_status = "finished"
    assert (await daily.client.get(PATH)).json()["run_active"] is False


async def test_schedule_tells_only_about_new_problems(
    daily: Harness, remote: FakeDailyClaimer, sent: list[dict[str, Any]]
) -> None:
    await turn_on(daily)
    now = "2027-01-02T09:00:01.000Z"
    remote.run_accounts = [
        run_account("Alice", "claimed", now),
        run_account("Bob", "needs_sign_in", now),
        run_account("Carol", "failed", now, "The button wasn't found."),
        # Claimed earlier today, and never signed in.
        run_account("Dave", "failed", "2027-01-02T03:00:00.000Z", "Old problem"),
        run_account("Erin", "needs_sign_in", None),
    ]
    await run_schedule(daily)
    assert ("POST", "/run", {"manual": False}) in remote.calls
    [message] = sent
    assert message["event"] == "daily_claims"
    assert message["title"] == "2 daily claims need you"
    assert message["message"] == (
        "• Forum, Bob: sign in again\n• Forum, Carol: The button wasn't found."
    )
    assert message["link"].endswith("/?view=daily")

    remote.run_accounts = [run_account("Alice", "claimed", now)]
    await run_schedule(daily)
    assert len(sent) == 1


async def test_schedule_retries_and_then_tells(
    daily: Harness, remote: FakeDailyClaimer, sent: list[dict[str, Any]]
) -> None:
    await turn_on(daily)
    remote.down = True
    await run_schedule(daily)
    assert [item["title"] for item in sent] == ["Today's daily claims didn't start"]


async def test_results_survive_a_restart(
    daily: Harness, remote: FakeDailyClaimer, sent: list[dict[str, Any]]
) -> None:
    await turn_on(daily)
    remote.run_status = "running"
    service = daily.app.state.daily_claimer
    service.start_scheduled()
    await wait_until(lambda: ("GET", "/runs/run1", None) in remote.calls)
    await service.shutdown()

    remote.run_status = "finished"
    remote.run_accounts = [run_account("Bob", "needs_sign_in", "2027-01-02T09:00:01.000Z")]
    await service.start_checks()
    await service._run_task
    assert [item["title"] for item in sent] == ["1 daily claim needs you"]
    assert await daily.app.state.db.read_state("daily_claimer_run") is None


async def test_alerts_once_when_down_and_once_when_back(
    daily: Harness, remote: FakeDailyClaimer, sent: list[dict[str, Any]]
) -> None:
    await turn_on(daily)
    service = daily.app.state.daily_claimer
    remote.down = True
    for _ in range(5):
        await service.check()
    remote.down = False
    await service.check()
    await service.check()
    assert [item["title"] for item in sent] == [
        "Daily Claimer stopped working",
        "Daily Claimer is working again",
    ]


def test_sign_in_window(tmp_path: Path, remote: FakeDailyClaimer) -> None:
    docker = FakeDocker()
    docker.mount_sources["/app/data"] = "/srv/dewcatcher/data"
    calls: list[tuple[str, dict[str, Any]]] = []

    async def connector(uri: str, **options: Any) -> FakeUpstream:
        calls.append((uri, options))
        return FakeUpstream(initial=[b"RFB"])

    app = create_app(
        settings=make_settings(tmp_path, daily_claimer_image="daily:0.1"),
        docker_backend=docker,
        vnc_connector=connector,
        daily_claimer_transport=httpx.MockTransport(remote.handle),
    )
    with TestClient(app) as client:
        assert client.post(f"{PATH}/start").status_code == 204
        response = client.post(f"{PATH}/accounts/alice/sign-in", json={"width": 800, "height": 600})
        assert response.json()["id"] == "w1"
        with client.websocket_connect("/vnc/daily/w1/screen", subprotocols=["binary"]) as screen:
            assert screen.receive_bytes() == b"RFB"
    [(uri, options)] = calls
    assert uri == "ws://172.30.0.1:8080/vnc/w1"
    assert options["origin"] == "http://172.30.0.1:8080"
    assert options["additional_headers"]["Cookie"].startswith("dc=s")
