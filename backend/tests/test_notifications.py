from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.services.notifications import (
    NOTIFICATION_EVENTS,
    NotificationConfigurationError,
    NotificationService,
)
from tests.conftest import FakeDocker, make_settings, wait_for_run, wait_for_unlock, wait_until


def _json_body(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content)


async def _wait_for_async(predicate: Callable[[], Any], timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met in time")


@asynccontextmanager
async def _app_client(
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[tuple[httpx.AsyncClient, FakeDocker, FastAPI]]:
    fake_docker = FakeDocker()
    app = create_app(
        settings=settings,
        docker_backend=fake_docker,
        notification_transport=transport,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            yield client, fake_docker, app


def test_notification_settings_validate_urls(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="http"):
        make_settings(tmp_path, webhook_url="ftp://example.test/hook")

    settings = make_settings(tmp_path, public_url="https://dewcatcher.example/")
    assert settings.public_url == "https://dewcatcher.example"


async def test_notification_service_sends_all_channels_and_records_deliveries(
    tmp_path: Path,
) -> None:
    settings = make_settings(
        tmp_path,
        ntfy_url="https://ntfy.test",
        ntfy_topic="dewcatcher-test",
        ntfy_token="ntfy-secret",
        discord_webhook_url="https://discord.test/api/webhooks/1/abc",
        webhook_url="https://hook.test/events",
        webhook_token="hook-secret",
        public_url="https://dewcatcher.test",
    )
    settings.ensure_directories()
    db = Database(settings.db_path)
    await db.initialize()

    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/api/webhooks/1/abc":
            return httpx.Response(204)
        return httpx.Response(200, json={"ok": True})

    service = NotificationService(
        settings=settings,
        db=db,
        transport=httpx.MockTransport(handler),
    )
    assert service.active is True
    assert service.configured_channels() == ["ntfy", "discord", "webhook"]

    status = service.status()
    assert status["enabled"] is True
    assert status["active"] is True
    assert [channel["name"] for channel in status["channels"]] == [
        "ntfy",
        "discord",
        "webhook",
    ]
    assert all(channel["configured"] for channel in status["channels"])
    assert status["events"] == list(NOTIFICATION_EVENTS)

    results = await service.notify(
        event="claims",
        title="Claimed 2 items — Steam",
        message="• Game A\n• Game B",
        store_id="steam",
        run_id="run-1",
        link="https://dewcatcher.test/?view=claims&store=steam",
    )
    assert [result.channel for result in results] == ["ntfy", "discord", "webhook"]
    assert all(result.status == "sent" and result.error is None for result in results)
    assert all(result.delivery_id is not None for result in results)

    by_host = {request.url.host: request for request in requests}
    ntfy = by_host["ntfy.test"]
    assert ntfy.method == "POST"
    assert ntfy.headers["authorization"] == "Bearer ntfy-secret"
    assert _json_body(ntfy) == {
        "topic": "dewcatcher-test",
        "title": "Claimed 2 items — Steam",
        "message": "• Game A\n• Game B",
        "priority": 3,
        "click": "https://dewcatcher.test/?view=claims&store=steam",
    }

    discord = by_host["discord.test"]
    discord_body = _json_body(discord)
    assert discord_body["username"] == "Dewcatcher"
    assert discord_body["content"] == (
        "**Claimed 2 items — Steam**\n• Game A\n• Game B\n"
        "https://dewcatcher.test/?view=claims&store=steam"
    )

    webhook = by_host["hook.test"]
    assert webhook.headers["authorization"] == "Bearer hook-secret"
    assert webhook.headers["user-agent"] == "Dewcatcher"
    webhook_body = _json_body(webhook)
    assert webhook_body["event"] == "claims"
    assert webhook_body["title"] == "Claimed 2 items — Steam"
    assert webhook_body["message"] == "• Game A\n• Game B"
    assert webhook_body["store_id"] == "steam"
    assert webhook_body["run_id"] == "run-1"
    assert webhook_body["link"] == "https://dewcatcher.test/?view=claims&store=steam"
    assert webhook_body["timestamp"].endswith("Z")

    deliveries = await service.list_deliveries()
    assert deliveries["total"] == 3
    assert {item["channel"] for item in deliveries["items"]} == {
        "ntfy",
        "discord",
        "webhook",
    }
    assert all(item["status"] == "sent" for item in deliveries["items"])
    assert all(item["store_id"] == "steam" for item in deliveries["items"])
    assert all(item["run_id"] == "run-1" for item in deliveries["items"])

    test_results = await service.send_test()
    assert [result.channel for result in test_results] == ["ntfy", "discord", "webhook"]
    test_deliveries = await service.list_deliveries(event="test")
    assert test_deliveries["total"] == 3
    assert all(item["title"] == "Dewcatcher test notification" for item in test_deliveries["items"])


async def test_notification_failure_is_isolated_and_recorded(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        discord_webhook_url="https://discord.test/hook",
        webhook_url="https://hook.test/events",
    )
    settings.ensure_directories()
    db = Database(settings.db_path)
    await db.initialize()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "discord.test":
            return httpx.Response(503, text="discord unavailable")
        return httpx.Response(204)

    service = NotificationService(
        settings=settings,
        db=db,
        transport=httpx.MockTransport(handler),
    )
    results = await service.notify(
        event="run_failed",
        title="Run failed — Steam",
        message="container exited with code 1",
        store_id="steam",
    )
    assert [(result.channel, result.status) for result in results] == [
        ("discord", "failed"),
        ("webhook", "sent"),
    ]
    assert results[0].error == "HTTP 503: discord unavailable"
    assert results[1].error is None

    failures = await service.list_deliveries(delivery_status="failed", channel="discord")
    assert failures["total"] == 1
    failure = failures["items"][0]
    assert failure["event"] == "run_failed"
    assert failure["error"] == "HTTP 503: discord unavailable"

    sent = await service.list_deliveries(delivery_status="sent")
    assert sent["total"] == 1
    assert sent["items"][0]["channel"] == "webhook"


async def test_notifications_disabled_or_unconfigured_are_noops(tmp_path: Path) -> None:
    disabled = make_settings(
        tmp_path,
        notifications_enabled=False,
        webhook_url="https://hook.test/events",
    )
    disabled.ensure_directories()
    db = Database(disabled.db_path)
    await db.initialize()
    service = NotificationService(settings=disabled, db=db)
    assert service.active is False
    assert service.status()["enabled"] is False
    assert service.status()["channels"][2]["configured"] is True
    assert await service.notify(event="test", title="x", message="y") == []
    with pytest.raises(NotificationConfigurationError, match="disabled"):
        await service.send_test()

    unconfigured = make_settings(tmp_path / "empty")
    unconfigured.ensure_directories()
    db2 = Database(unconfigured.db_path)
    await db2.initialize()
    service2 = NotificationService(settings=unconfigured, db=db2)
    assert service2.active is False
    assert service2.configured_channels() == []
    with pytest.raises(NotificationConfigurationError, match="No notification channels"):
        await service2.send_test()


async def test_notifications_api_status_deliveries_and_test(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, webhook_url="https://hook.test/events")
    sent_requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        sent_requests.append(request)
        return httpx.Response(204)

    async with _app_client(settings, httpx.MockTransport(handler)) as (client, _, _):
        status_response = await client.get("/api/notifications/status")
        assert status_response.status_code == 200
        payload = status_response.json()
        assert payload["enabled"] is True
        assert payload["active"] is True
        channels = {channel["name"]: channel for channel in payload["channels"]}
        assert channels["webhook"]["configured"] is True
        assert channels["discord"]["configured"] is False
        assert channels["ntfy"]["configured"] is False
        assert payload["events"] == list(NOTIFICATION_EVENTS)

        empty = await client.get("/api/notifications/deliveries")
        assert empty.status_code == 200
        assert empty.json()["total"] == 0

        test_response = await client.post("/api/notifications/test")
        assert test_response.status_code == 200
        result = test_response.json()
        assert result["total"] == 1
        assert result["sent"] == 1
        assert result["failed"] == 0
        assert result["results"][0]["event"] == "test"
        assert result["results"][0]["channel"] == "webhook"
        assert result["results"][0]["status"] == "sent"
        assert len(sent_requests) == 1

        listed = await client.get("/api/notifications/deliveries", params={"event": "test"})
        assert listed.status_code == 200
        assert listed.json()["total"] == 1
        invalid_filter = await client.get(
            "/api/notifications/deliveries",
            params={"channel": "x"},
        )
        assert invalid_filter.status_code == 422


async def test_notifications_test_endpoint_requires_configured_channel(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with _app_client(settings) as (client, _, _):
        response = await client.post("/api/notifications/test")
        assert response.status_code == 400
        assert "No notification channels" in response.json()["detail"]
        deliveries = await client.get("/api/notifications/deliveries")
        assert deliveries.json()["total"] == 0


async def test_runner_sends_claim_failure_and_auth_notifications(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        webhook_url="https://hook.test/events",
        public_url="https://dewcatcher.test",
    )
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(204)

    async with _app_client(settings, httpx.MockTransport(handler)) as (client, docker, app):
        # Claims notification + notified_at update.
        docker.log_chunks = [b"\xe2\x9c\x93 Claimed 'Game A'!\n'Game B': claimed.\n"]
        started = await client.post("/api/stores/steam/run")
        assert started.status_code == 202
        run_id = started.json()["id"]
        finished = await wait_for_run(client, run_id)
        assert finished["status"] == "succeeded"
        await wait_for_unlock(app, "steam")
        await wait_until(
            lambda: any(_json_body(request).get("event") == "claims" for request in requests)
        )
        claim_payload = _json_body(requests[-1])
        assert claim_payload["title"] == "Claimed 2 items — Steam"
        assert claim_payload["message"] == "• Game A\n• Game B"
        assert claim_payload["store_id"] == "steam"
        assert claim_payload["run_id"] == run_id
        assert claim_payload["link"] == "https://dewcatcher.test/?view=claims&store=steam"

        async def claims_notified() -> bool:
            response = await client.get("/api/claimed-items", params={"run_id": run_id})
            return all(item["notified_at"] is not None for item in response.json()["items"])

        await _wait_for_async(claims_notified)

        notified_claims = await client.get("/api/claimed-items", params={"notified": "true"})
        assert notified_claims.json()["total"] == 2
        unnotified_claims = await client.get("/api/claimed-items", params={"notified": "false"})
        assert unnotified_claims.json()["total"] == 0

        # Failed run notification.
        requests.clear()
        docker.log_chunks = [b"ERROR    Fatal error during Steam flow\n"]
        docker.exit_code = 0
        failed_start = await client.post("/api/stores/steam/run")
        failed_run_id = failed_start.json()["id"]
        failed = await wait_for_run(client, failed_run_id)
        assert failed["status"] == "failed"
        await wait_for_unlock(app, "steam")
        await wait_until(lambda: len(requests) == 1)
        failed_payload = _json_body(requests[0])
        assert failed_payload["event"] == "run_failed"
        assert failed_payload["title"] == "Run failed — Steam"
        assert failed_payload["message"] == "ERROR    Fatal error during Steam flow"
        assert failed_payload["link"] == f"https://dewcatcher.test/?view=runs&run={failed_run_id}"

        # Auth required notification only fires on the needs_auth transition.
        requests.clear()
        docker.log_chunks = [b"WARNING  [Steam] manual login needed\n"]
        auth_start = await client.post("/api/stores/steam/run")
        auth_run_id = auth_start.json()["id"]
        auth_run = await wait_for_run(client, auth_run_id)
        assert auth_run["status"] == "needs_auth"
        await wait_for_unlock(app, "steam")
        await wait_until(lambda: len(requests) == 1)
        auth_payload = _json_body(requests[0])
        assert auth_payload["event"] == "auth_required"
        assert auth_payload["title"] == "Login required — Steam"
        assert auth_payload["link"] == "https://dewcatcher.test/?login=steam"

        requests.clear()
        docker.log_chunks = [b"WARNING  [Steam] manual login needed\n"]
        second_start = await client.post("/api/stores/steam/run")
        second_run_id = second_start.json()["id"]
        second_run = await wait_for_run(client, second_run_id)
        assert second_run["status"] == "needs_auth"
        await wait_for_unlock(app, "steam")
        await asyncio.sleep(0.05)
        assert requests == []

        deliveries = (await client.get("/api/notifications/deliveries")).json()
        assert deliveries["total"] == 3
        assert {item["event"] for item in deliveries["items"]} == {
            "claims",
            "run_failed",
            "auth_required",
        }


async def test_notification_failure_does_not_fail_run_or_mark_claims_notified(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, webhook_url="https://hook.test/events")

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="receiver exploded")

    async with _app_client(settings, httpx.MockTransport(handler)) as (client, docker, app):
        docker.log_chunks = [b"'Game A': claimed.\n"]
        started = await client.post("/api/stores/steam/run")
        run_id = started.json()["id"]
        finished = await wait_for_run(client, run_id)
        assert finished["status"] == "succeeded"
        await wait_for_unlock(app, "steam")

        async def failed_delivery_recorded() -> bool:
            response = await client.get("/api/notifications/deliveries")
            return response.json()["total"] == 1

        await _wait_for_async(failed_delivery_recorded)

        deliveries = (await client.get("/api/notifications/deliveries")).json()
        delivery = deliveries["items"][0]
        assert delivery["event"] == "claims"
        assert delivery["channel"] == "webhook"
        assert delivery["status"] == "failed"
        assert delivery["error"] == "HTTP 500: receiver exploded"

        claims = (await client.get("/api/claimed-items", params={"run_id": run_id})).json()
        assert len(claims["items"]) == 1
        assert claims["items"][0]["notified_at"] is None

        test_response = await client.post("/api/notifications/test")
        assert test_response.status_code == 200
        result = test_response.json()
        assert result["total"] == 1
        assert result["sent"] == 0
        assert result["failed"] == 1
        assert result["results"][0]["status"] == "failed"
        assert result["results"][0]["error"] == "HTTP 500: receiver exploded"


async def test_disabled_notifications_are_noop_for_runner_and_api(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        notifications_enabled=False,
        webhook_url="https://hook.test/events",
    )
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(204)

    async with _app_client(settings, httpx.MockTransport(handler)) as (client, docker, app):
        docker.log_chunks = [b"\xe2\x9c\x93 Claimed 'Game A'!\n"]
        started = await client.post("/api/stores/steam/run")
        run_id = started.json()["id"]
        finished = await wait_for_run(client, run_id)
        assert finished["status"] == "succeeded"
        await wait_for_unlock(app, "steam")
        await asyncio.sleep(0.05)

        assert requests == []
        deliveries = (await client.get("/api/notifications/deliveries")).json()
        assert deliveries["total"] == 0
        claims = (await client.get("/api/claimed-items", params={"run_id": run_id})).json()
        assert claims["items"][0]["notified_at"] is None
        status_payload = (await client.get("/api/notifications/status")).json()
        assert status_payload["enabled"] is False
        assert status_payload["active"] is False
        test_response = await client.post("/api/notifications/test")
        assert test_response.status_code == 400
        assert "disabled" in test_response.json()["detail"]
