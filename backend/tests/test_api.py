from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings
from app.db import Database, utc_now_iso
from app.main import create_app
from tests.conftest import (
    FakeDocker,
    Harness,
    make_settings,
    wait_for_run,
    wait_for_unlock,
    wait_until,
)


def parse_sse(body: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        event: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            field, _, value = line.partition(": ")
            if field == "id":
                event["id"] = int(value)
            elif field == "event":
                event["event"] = value
            elif field == "data":
                event["data"] = json.loads(value)
        if event:
            events.append(event)
    return events


async def test_health_and_dev_root(harness: Harness) -> None:
    response = await harness.client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": "0.1.0",
        "database": "ok",
        "scheduler_running": False,
    }

    root = await harness.client.get("/")
    assert root.status_code == 200
    assert root.json()["service"] == "Dewcatcher"
    assert "not built" in root.json()["ui"]


async def test_stores_list_get_and_patch_validation(harness: Harness) -> None:
    response = await harness.client.get("/api/stores")
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"items", "total", "limit", "offset"}
    assert payload["total"] == 14
    assert payload["limit"] == 100
    assert payload["offset"] == 0
    assert [store["id"] for store in payload["items"]] == [
        "steam",
        "epic",
        "fab",
        "prime",
        "gog",
        "microsoft",
        "ubisoft",
        "unity",
        "aliexpress",
        "itchio",
        "fanatical",
        "indiegala",
        "alienware",
        "legacygames",
    ]
    assert all(store["enabled"] is False for store in payload["items"])
    assert all(store["needs_auth"] is False for store in payload["items"])

    page = await harness.client.get("/api/stores", params={"limit": 5, "offset": 2})
    assert page.status_code == 200
    assert page.json()["total"] == 14
    assert page.json()["limit"] == 5
    assert page.json()["offset"] == 2
    assert [store["id"] for store in page.json()["items"]] == [
        "fab",
        "prime",
        "gog",
        "microsoft",
        "ubisoft",
    ]

    steam = await harness.client.get("/api/stores/steam")
    assert steam.status_code == 200
    assert steam.json()["display_name"] == "Steam"
    assert (await harness.client.get("/api/stores/nope")).status_code == 404

    updated = await harness.client.patch(
        "/api/stores/steam",
        json={"enabled": True},
    )
    assert updated.status_code == 200
    steam_data = updated.json()
    assert steam_data["enabled"] is True

    persisted = await harness.client.get("/api/stores/steam")
    assert persisted.json()["enabled"] is True

    extra_field = await harness.client.patch("/api/stores/steam", json={"display_name": "Renamed"})
    assert extra_field.status_code == 422

    null_enabled = await harness.client.patch("/api/stores/steam", json={"enabled": None})
    assert null_enabled.status_code == 422

    cleared = await harness.client.patch("/api/stores/steam", json={"enabled": False})
    assert cleared.status_code == 200
    assert cleared.json()["enabled"] is False

    missing = await harness.client.patch("/api/stores/nope", json={"enabled": True})
    assert missing.status_code == 404


async def test_manual_run_runs_and_claimed_items_endpoints(harness: Harness) -> None:
    harness.docker.log_chunks = [
        b"\xe2\x9c\x93 Claimed 'Game A'!\n",
        b"'Game B': claimed.\n",
    ]
    response = await harness.client.post("/api/stores/steam/run")
    assert response.status_code == 202
    queued = response.json()
    run_id = queued["id"]
    assert [store["store_id"] for store in queued["stores"]] == ["steam"]
    assert queued["trigger"] == "manual"
    assert queued["status"] in {"queued", "running"}

    finished = await wait_for_run(harness.client, run_id)
    await wait_for_unlock(harness.app, "steam")
    assert finished["status"] == "succeeded"
    assert finished["exit_code"] == 0
    assert finished["error"] is None
    assert finished["container_id"] == "cid-000001"
    assert finished["started_at"] is not None
    assert finished["finished_at"] is not None

    fetched = await harness.client.get(f"/api/runs/{run_id}")
    assert fetched.status_code == 200
    assert fetched.json() == finished
    assert (await harness.client.get("/api/runs/missing")).status_code == 404

    runs = await harness.client.get("/api/runs")
    assert runs.status_code == 200
    assert runs.json()["total"] == 1
    assert runs.json()["items"][0]["id"] == run_id
    assert runs.json()["limit"] == 50
    assert runs.json()["offset"] == 0

    filtered = await harness.client.get(
        "/api/runs", params={"store_id": "steam", "status": "succeeded"}
    )
    assert filtered.json()["total"] == 1
    other_store = await harness.client.get("/api/runs", params={"store_id": "epic"})
    assert other_store.json()["total"] == 0
    other_status = await harness.client.get("/api/runs", params={"status": "failed"})
    assert other_status.json()["total"] == 0
    bad_status = await harness.client.get("/api/runs", params={"status": "bogus"})
    assert bad_status.status_code == 422

    claims = await harness.client.get("/api/claimed-items")
    assert claims.status_code == 200
    claims_payload = claims.json()
    assert claims_payload["total"] == 2
    assert claims_payload["limit"] == 50
    assert claims_payload["offset"] == 0
    assert [item["title"] for item in claims_payload["items"]] == ["Game B", "Game A"]
    assert all(item["store_id"] == "steam" for item in claims_payload["items"])
    assert all(item["run_id"] == run_id for item in claims_payload["items"])
    assert all(item["notified_at"] is None for item in claims_payload["items"])

    by_run = await harness.client.get("/api/claimed-items", params={"run_id": run_id})
    assert by_run.json()["total"] == 2
    by_store = await harness.client.get("/api/claimed-items", params={"store_id": "epic"})
    assert by_store.json()["total"] == 0
    paged = await harness.client.get("/api/claimed-items", params={"limit": 1, "offset": 1})
    assert paged.json()["total"] == 2
    assert len(paged.json()["items"]) == 1
    unnotified = await harness.client.get("/api/claimed-items", params={"notified": "false"})
    assert unnotified.json()["total"] == 2
    notified = await harness.client.get("/api/claimed-items", params={"notified": "true"})
    assert notified.json()["total"] == 0
    bad_notified = await harness.client.get("/api/claimed-items", params={"notified": "maybe"})
    assert bad_notified.status_code == 422

    missing_store_run = await harness.client.post("/api/stores/nope/run")
    assert missing_store_run.status_code == 404


async def test_busy_store_returns_409_while_other_stores_can_run(harness: Harness) -> None:
    gate = threading.Event()
    harness.docker.stream_gate = gate
    try:
        first = await harness.client.post("/api/stores/steam/run")
        assert first.status_code == 202
        first_run_id = first.json()["id"]
        await wait_until(harness.docker.stream_started.is_set)

        busy = await harness.client.post("/api/stores/steam/run")
        assert busy.status_code == 409
        assert "Steam" in busy.json()["detail"]

        other = await harness.client.post("/api/stores/epic/run")
        assert other.status_code == 202
        other_run_id = other.json()["id"]
    finally:
        gate.set()

    assert (await wait_for_run(harness.client, first_run_id))["status"] == "succeeded"
    assert (await wait_for_run(harness.client, other_run_id))["status"] == "succeeded"
    await wait_for_unlock(harness.app, "steam")
    await wait_for_unlock(harness.app, "epic")

    harness.docker.stream_gate = None
    again = await harness.client.post("/api/stores/steam/run")
    assert again.status_code == 202
    await wait_for_run(harness.client, again.json()["id"])
    await wait_for_unlock(harness.app, "steam")


async def test_run_all_and_cancel(harness: Harness) -> None:
    client = harness.client
    nothing_enabled = await client.post("/api/runs", json={})
    assert nothing_enabled.status_code == 409
    for store_id in ("gog", "steam"):
        await client.patch(f"/api/stores/{store_id}", json={"enabled": True})

    harness.docker.stream_gate = threading.Event()
    started = await client.post("/api/runs", json={})
    assert started.status_code == 202
    run_id = started.json()["id"]
    assert [store["store_id"] for store in started.json()["stores"]] == ["steam", "gog"]
    await wait_until(harness.docker.stream_started.is_set)
    assert harness.docker.created[0]["environment"]["STORES"] == "steam,gog"

    # A second run waits its turn and can be cancelled before it starts.
    second = (await client.post("/api/runs", json={"store_ids": ["epic"]})).json()
    cancelled = await client.post(f"/api/runs/{second['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert (await client.get("/api/stores/epic")).json()["last_run_at"] is None

    assert (await client.post(f"/api/runs/{run_id}/cancel")).status_code == 200
    finished = await wait_for_run(client, run_id)
    assert finished["status"] == "cancelled"
    assert {store["status"] for store in finished["stores"]} == {"cancelled"}
    assert len(harness.docker.created) == 1

    assert (await client.post(f"/api/runs/{run_id}/cancel")).status_code == 409
    assert (await client.post("/api/runs/missing/cancel")).status_code == 404
    assert (await client.post("/api/runs", json={"store_ids": ["nope"]})).status_code == 404
    assert (await client.post("/api/runs", json={"store_ids": []})).status_code == 422


async def test_sse_run_logs_replay_after_and_last_event_id(harness: Harness) -> None:
    harness.docker.log_chunks = [b"line one\nline two\n"]
    started = await harness.client.post("/api/stores/steam/run")
    run_id = started.json()["id"]
    finished = await wait_for_run(harness.client, run_id)
    await wait_for_unlock(harness.app, "steam")
    assert finished["status"] == "succeeded"

    log_path = harness.settings.runs_log_dir / f"{run_id}.log"
    log_lines = log_path.read_text(encoding="utf-8").splitlines()
    assert "line one" in log_lines
    assert "line two" in log_lines

    response = await harness.client.get(f"/api/runs/{run_id}/logs")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    events = parse_sse(response.text)
    log_events = [event for event in events if event.get("event") != "end"]
    assert [event["id"] for event in log_events] == list(range(1, len(log_lines) + 1))
    assert [event["data"]["line"] for event in log_events] == log_lines
    assert events[-1] == {"event": "end", "data": {}}

    after = await harness.client.get(f"/api/runs/{run_id}/logs", params={"after": 3})
    after_events = parse_sse(after.text)
    after_logs = [event for event in after_events if event.get("event") != "end"]
    assert [event["id"] for event in after_logs] == list(range(4, len(log_lines) + 1))
    assert after_events[-1] == {"event": "end", "data": {}}

    resume = await harness.client.get(f"/api/runs/{run_id}/logs", headers={"Last-Event-ID": "3"})
    resume_events = parse_sse(resume.text)
    assert [event["id"] for event in resume_events if event.get("event") != "end"] == list(
        range(4, len(log_lines) + 1)
    )
    assert resume_events[-1] == {"event": "end", "data": {}}

    invalid_resume = await harness.client.get(
        f"/api/runs/{run_id}/logs", headers={"Last-Event-ID": "nope"}
    )
    invalid_events = parse_sse(invalid_resume.text)
    assert len([e for e in invalid_events if e.get("event") != "end"]) == len(log_lines)

    assert (await harness.client.get("/api/runs/missing/logs")).status_code == 404


async def test_log_event_generator_live_keepalive_and_close() -> None:
    from app.api.runs import _log_event_generator
    from app.services.log_bus import LogBus, format_sse_end, format_sse_log

    bus = LogBus()
    bus.open("run-live")
    bus.publish("run-live", "first")
    generator = _log_event_generator(
        run_id="run-live",
        log_bus=bus,
        log_path=Path("unused.log"),
        after_seq=0,
        keepalive_seconds=0.01,
    )
    assert await anext(generator) == format_sse_log(1, "first")

    next_item = asyncio.create_task(anext(generator))
    await asyncio.sleep(0)
    assert await next_item == ": keepalive\n\n"

    next_item = asyncio.create_task(anext(generator))
    await asyncio.sleep(0)
    bus.publish("run-live", "second")
    assert await next_item == format_sse_log(2, "second")

    next_item = asyncio.create_task(anext(generator))
    await asyncio.sleep(0)
    bus.close("run-live")
    assert await next_item == format_sse_end()
    assert await anext(generator, None) is None


async def test_startup_reconciliation_and_static_frontend(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, reconcile_on_startup=True)
    settings.ensure_directories()
    db = Database(settings.db_path)
    await db.initialize()
    async with db.connect() as conn:
        await conn.execute(
            """
            INSERT INTO runs (id, "trigger", status, created_at)
            VALUES ('stale-run', 'manual', 'running', ?)
            """,
            (utc_now_iso(),),
        )
        await conn.commit()

    static_dir = settings.static_dir
    static_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text("<!doctype html><title>Dewcatcher UI</title>", "utf-8")
    (static_dir / "assets").mkdir()
    (static_dir / "assets" / "app.js").write_text("console.log('dewcatcher')", "utf-8")

    fake_docker = FakeDocker()
    fake_docker.cleanup_returns = ["orphan"]
    app = create_app(settings=settings, docker_backend=fake_docker)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            stale = await client.get("/api/runs/stale-run")
            assert stale.json()["status"] == "failed"
            assert stale.json()["error"] == "Interrupted by control-plane restart"
            assert fake_docker.cleaned_labels == [
                {"dewcatcher.managed": "true", "dewcatcher.kind": "fgc"},
                {"dewcatcher.managed": "true", "dewcatcher.kind": "login"},
            ]

            root = await client.get("/")
            assert root.status_code == 200
            assert "Dewcatcher UI" in root.text
            asset = await client.get("/assets/app.js")
            assert asset.status_code == 200
            assert "dewcatcher" in asset.text
            health = await client.get("/api/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"


def test_make_settings_defaults_are_test_isolated(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    assert isinstance(settings, Settings)
    assert settings.scheduler_enabled is False
    assert settings.reconcile_on_startup is False
