from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.main import create_app
from app.services.docker_client import BindMount, DockerError, PublishedPort
from app.services.drop_workers import (
    DropWorkerConfigError,
    load_drop_worker_definitions,
    parse_byte_size,
)
from tests.conftest import FakeDocker, make_settings


def twitch_worker(**overrides: Any) -> dict[str, Any]:
    worker: dict[str, Any] = {
        "id": "twitch-miner",
        "name": "Twitch Drops Miner",
        "platform": "twitch",
        "image": "rangermix/twitch-drops-miner:latest",
        "host_data_path": "/host/drop-workers/twitch",
        "data_mount_path": "/app/data",
        "internal_ui_port": 8080,
        "environment": {"TZ": "UTC", "ALLOWED_HOSTS": "example.com"},
        "command": None,
        "stop_timeout": 30,
        "init": True,
        "shm_size": "256m",
    }
    worker.update(overrides)
    return worker


def kick_worker(**overrides: Any) -> dict[str, Any]:
    worker: dict[str, Any] = {
        "id": "kick-miner",
        "name": "Kick Drops Miner",
        "platform": "kick",
        "image": "ghcr.io/grubdrops/grubdrops:latest",
        "host_data_path": "/host/drop-workers/kick",
        "data_mount_path": "/data",
        "environment": {"GRUB_SECURE_COOKIES": "0", "TZ": "Europe/Warsaw"},
        "command": ["python", "main.py"],
        "stop_timeout": 20,
        "init": False,
        "shm_size": None,
    }
    worker.update(overrides)
    return worker


ANY_ADDRESS_PORT = {"container_port": 8080, "host_port": 5800, "host_ip": "0.0.0.0"}


def with_mount(host_path: str, container_path: str) -> dict[str, Any]:
    return twitch_worker(extra_mounts=[{"host_path": host_path, "container_path": container_path}])


def with_ports(*ports: dict[str, Any]) -> dict[str, Any]:
    return twitch_worker(
        ports=[{"container_port": 8080, "host_port": 5800, **port} for port in ports]
    )


@asynccontextmanager
async def open_app(
    settings: Settings,
    *,
    docker: FakeDocker | None = None,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, FakeDocker]]:
    fake_docker = docker or FakeDocker()
    app = create_app(settings=settings, docker_backend=fake_docker)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client, fake_docker


def write_workers(settings: Settings, workers: list[dict[str, Any]]) -> None:
    settings.drop_workers_file.write_text(
        json.dumps({"workers": workers}),
        encoding="utf-8",
    )


def test_load_drop_worker_definitions_and_defaults(tmp_path: Path) -> None:
    path = tmp_path / "drop_workers.json"
    assert load_drop_worker_definitions(path) == {}
    assert load_drop_worker_definitions(tmp_path / "missing.json") == {}

    path.write_text(
        json.dumps(
            {
                "workers": [
                    twitch_worker(),
                    {
                        "id": "minimal",
                        "name": "Minimal Worker",
                        "platform": "kick",
                        "image": "worker:latest",
                        "host_data_path": "/host/minimal",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    definitions = load_drop_worker_definitions(path)
    assert list(definitions) == ["twitch-miner", "minimal"]
    twitch = definitions["twitch-miner"]
    assert twitch.shm_size == 256 * 1024 * 1024
    assert twitch.environment == {"TZ": "UTC", "ALLOWED_HOSTS": "example.com"}
    assert twitch.internal_ui_port == 8080
    minimal = definitions["minimal"]
    assert minimal.data_mount_path == "/data"
    assert minimal.internal_ui_port is None
    assert minimal.environment == {}
    assert minimal.command is None
    assert minimal.stop_timeout == 30
    assert minimal.init is True
    assert minimal.shm_size is None


def test_command_allows_empty_string_arguments(tmp_path: Path) -> None:
    path = tmp_path / "drop_workers.json"
    path.write_text(
        json.dumps({"workers": [twitch_worker(command=["redis-server", "--save", ""])]}),
        encoding="utf-8",
    )
    definitions = load_drop_worker_definitions(path)
    assert definitions["twitch-miner"].command == ["redis-server", "--save", ""]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{", "Invalid JSON"),
        (json.dumps({"workers": [twitch_worker(), twitch_worker()]}), "Duplicate"),
        (json.dumps({"workers": [twitch_worker(platform="youtube")]}), "platform"),
        (json.dumps({"workers": [twitch_worker(host_data_path="relative")]}), "absolute"),
        (json.dumps({"workers": [twitch_worker(data_mount_path="data")]}), "absolute"),
        (json.dumps({"workers": [twitch_worker(id="Bad Id")]}), "Worker id"),
        (json.dumps({"workers": [twitch_worker(environment={"BAD-KEY": "x"})]}), "environment"),
        (json.dumps({"workers": [twitch_worker(extra_field=True)]}), "extra_field"),
        (json.dumps({"workers": [twitch_worker(shm_size="big")]}), "Invalid byte size"),
        (json.dumps({"workers": [twitch_worker(command=[])]}), "command"),
        (json.dumps({"workers": [twitch_worker(stop_timeout=0)]}), "stop_timeout"),
        (json.dumps({"workers": [twitch_worker(internal_ui_port=70000)]}), "internal_ui_port"),
        (json.dumps({"unexpected": []}), "unexpected"),
        (json.dumps({"workers": [with_mount("cache", "/cache")]}), "absolute"),
        (json.dumps({"workers": [with_mount("/host/cache", "/")]}), "root folder"),
        (json.dumps({"workers": [with_mount("/host/a:b", "/cache")]}), "':'"),
        (json.dumps({"workers": [with_mount("/host/cache", "/app/data/")]}), "Two folders"),
        (json.dumps({"workers": [with_ports({"host_port": 0})]}), "host_port"),
        (json.dumps({"workers": [with_ports({"host_ip": "example.com"})]}), "IP address"),
        (json.dumps({"workers": [with_ports({}, {"container_port": 1})]}), "more than once"),
        (
            json.dumps({"workers": [with_ports({}), kick_worker(ports=[ANY_ADDRESS_PORT])]}),
            "more than once",
        ),
    ],
)
def test_invalid_drop_worker_config_is_rejected(
    tmp_path: Path,
    content: str,
    message: str,
) -> None:
    path = tmp_path / "drop_workers.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(DropWorkerConfigError, match=message):
        load_drop_worker_definitions(path)


def test_parse_byte_size() -> None:
    assert parse_byte_size(1024) == 1024
    assert parse_byte_size("256m") == 256 * 1024 * 1024
    assert parse_byte_size("1G") == 1024**3
    assert parse_byte_size("64MiB") == 64 * 1024 * 1024
    assert parse_byte_size("512b") == 512
    for invalid in (0, -1, True, "", "abc", "0m"):
        with pytest.raises(ValueError):
            parse_byte_size(invalid)


async def test_drop_worker_list_start_and_persistent_lifecycle(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    write_workers(settings, [twitch_worker(), kick_worker()])
    async with open_app(settings) as (app, client, fake):
        listing = await client.get("/api/drop-workers")
        assert listing.status_code == 200
        payload = listing.json()
        assert set(payload) == {"items", "total", "limit", "offset"}
        assert payload["total"] == 2
        assert payload["limit"] == 50
        assert payload["offset"] == 0
        assert [item["id"] for item in payload["items"]] == ["twitch-miner", "kick-miner"]
        for item in payload["items"]:
            assert item["status"] == "stopped"
            assert item["desired_state"] == "stopped"
            assert item["container_id"] is None
            assert item["last_error"] is None
            assert item["docker_status"] == "missing"
            assert item["running"] is False
            assert item["exit_code"] is None
            assert item["uptime_seconds"] is None
            assert item["memory_usage_bytes"] is None
            assert item["memory_limit_bytes"] is None

        by_platform = await client.get("/api/drop-workers", params={"platform": "twitch"})
        assert by_platform.json()["total"] == 1
        assert by_platform.json()["items"][0]["id"] == "twitch-miner"
        by_status = await client.get("/api/drop-workers", params={"status": "stopped"})
        assert by_status.json()["total"] == 2
        no_status = await client.get("/api/drop-workers", params={"status": "running"})
        assert no_status.json()["total"] == 0
        bad_platform = await client.get("/api/drop-workers", params={"platform": "nope"})
        assert bad_platform.status_code == 422
        bad_status = await client.get("/api/drop-workers", params={"status": "nope"})
        assert bad_status.status_code == 422
        paged = await client.get("/api/drop-workers", params={"limit": 1, "offset": 1})
        assert paged.json()["total"] == 2
        assert [item["id"] for item in paged.json()["items"]] == ["kick-miner"]

        for suffix in ("", "/start", "/stop", "/restart"):
            path = f"/api/drop-workers/missing{suffix}"
            response = await client.post(path) if suffix else await client.get(path)
            assert response.status_code == 404

        started = await client.post("/api/drop-workers/twitch-miner/start")
        assert started.status_code == 200
        worker = started.json()
        cid = worker["container_id"]
        assert cid == "cid-000001"
        assert worker["status"] == "running"
        assert worker["desired_state"] == "running"
        assert worker["last_error"] is None
        assert worker["running"] is True
        assert worker["docker_status"] == "running"
        assert worker["exit_code"] is None
        assert worker["uptime_seconds"] is not None and worker["uptime_seconds"] >= 0
        assert worker["memory_usage_bytes"] == 128 * 1024 * 1024
        assert worker["memory_limit_bytes"] == 512 * 1024 * 1024
        assert fake.pulled == ["rangermix/twitch-drops-miner:latest"]
        assert fake.started == [cid]
        assert len(fake.created) == 1
        created = fake.created[0]
        assert created["name"] == "dewcatcher-drop-twitch-miner"
        assert created["image"] == "rangermix/twitch-drops-miner:latest"
        assert created["command"] is None
        assert created["environment"] == {"TZ": "UTC", "ALLOWED_HOSTS": "example.com"}
        assert created["host_data_path"] == "/host/drop-workers/twitch"
        assert created["data_mount_path"] == "/app/data"
        assert created["network"] == "dewcatcher_net"
        labels = dict(created["labels"])
        assert labels.pop("dewcatcher.config_hash")
        assert labels == {
            "dewcatcher.managed": "true",
            "dewcatcher.kind": "drop_worker",
            "dewcatcher.worker_id": "twitch-miner",
            "dewcatcher.platform": "twitch",
        }
        assert created["tty"] is False
        assert created["init"] is True
        assert created["shm_size"] == 256 * 1024 * 1024
        assert created["stop_timeout"] == 30
        assert created["ports"] == []
        assert created["extra_mounts"] == []

        again = await client.post("/api/drop-workers/twitch-miner/start")
        assert again.status_code == 200
        assert again.json()["container_id"] == cid
        assert fake.started == [cid]
        assert len(fake.created) == 1

        stopped = await client.post("/api/drop-workers/twitch-miner/stop")
        assert stopped.status_code == 200
        stopped_worker = stopped.json()
        assert stopped_worker["status"] == "stopped"
        assert stopped_worker["desired_state"] == "stopped"
        assert stopped_worker["container_id"] == cid
        assert stopped_worker["running"] is False
        assert stopped_worker["docker_status"] == "exited"
        assert stopped_worker["exit_code"] == 0
        assert fake.stopped == [{"container_id": cid, "timeout": 30}]
        assert fake.removed == []
        assert cid in fake.containers

        restarted_after_start = await client.post("/api/drop-workers/twitch-miner/start")
        assert restarted_after_start.status_code == 200
        assert restarted_after_start.json()["container_id"] == cid
        assert fake.started == [cid, cid]
        assert len(fake.created) == 1

        restarted = await client.post("/api/drop-workers/twitch-miner/restart")
        assert restarted.status_code == 200
        assert restarted.json()["container_id"] == cid
        assert restarted.json()["status"] == "running"
        assert restarted.json()["running"] is True
        assert fake.stopped == [
            {"container_id": cid, "timeout": 30},
            {"container_id": cid, "timeout": 30},
        ]
        assert fake.started == [cid, cid, cid]
        assert len(fake.created) == 1

        kick_started = await client.post("/api/drop-workers/kick-miner/start")
        assert kick_started.status_code == 200
        kick_created = fake.created[1]
        assert kick_created["name"] == "dewcatcher-drop-kick-miner"
        assert kick_created["command"] == ["python", "main.py"]
        assert kick_created["environment"] == {
            "GRUB_SECURE_COOKIES": "0",
            "TZ": "Europe/Warsaw",
        }
        assert kick_created["data_mount_path"] == "/data"
        assert kick_created["init"] is False
        assert kick_created["shm_size"] is None
        assert kick_created["stop_timeout"] == 20
        assert kick_created["labels"]["dewcatcher.platform"] == "kick"

        fetched = await client.get("/api/drop-workers/twitch-miner")
        assert fetched.status_code == 200
        assert fetched.json()["container_id"] == cid
        assert fetched.json()["status"] == "running"

        # External removal clears the tracked container; the next start recreates it.
        fake.remove_container(cid)
        missing = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert missing["container_id"] is None
        assert missing["status"] == "failed"
        assert missing["last_error"] == "Container no longer exists"
        assert missing["docker_status"] == "missing"

        recreated = await client.post("/api/drop-workers/twitch-miner/start")
        assert recreated.status_code == 200
        new_cid = recreated.json()["container_id"]
        assert new_cid != cid
        assert recreated.json()["status"] == "running"
        assert len(fake.created) == 3
        assert app.state.locks.is_locked("steam") is False


async def test_drop_worker_action_errors_are_recorded_and_recoverable(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    write_workers(settings, [twitch_worker()])
    async with open_app(settings) as (app, client, fake):
        fake.create_error = DockerError("cannot create worker")
        failed_start = await client.post("/api/drop-workers/twitch-miner/start")
        assert failed_start.status_code == 503
        assert "cannot create worker" in failed_start.json()["detail"]
        worker = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert worker["status"] == "failed"
        assert worker["desired_state"] == "running"
        assert worker["last_error"] == "cannot create worker"
        assert worker["running"] is False
        assert worker["docker_status"] == "missing"
        assert worker["container_id"] is None

        fake.create_error = None
        started = await client.post("/api/drop-workers/twitch-miner/start")
        assert started.status_code == 200
        cid = started.json()["container_id"]
        assert started.json()["last_error"] is None

        fake.stop_error = DockerError("cannot stop worker")
        failed_stop = await client.post("/api/drop-workers/twitch-miner/stop")
        assert failed_stop.status_code == 503
        assert "cannot stop worker" in failed_stop.json()["detail"]
        worker = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert worker["status"] == "failed"
        assert worker["desired_state"] == "stopped"
        assert worker["last_error"] == "cannot stop worker"
        assert worker["running"] is True
        assert worker["docker_status"] == "running"

        fake.stop_error = None
        stopped = await client.post("/api/drop-workers/twitch-miner/stop")
        assert stopped.status_code == 200
        assert stopped.json()["status"] == "stopped"
        assert stopped.json()["last_error"] is None
        assert stopped.json()["container_id"] == cid

        fake.ensure_image_error = DockerError("image pull denied")
        failed_restart = await client.post("/api/drop-workers/twitch-miner/restart")
        assert failed_restart.status_code == 503
        worker = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert worker["status"] == "failed"
        assert worker["desired_state"] == "running"
        assert worker["last_error"] == "image pull denied"

        fake.ensure_image_error = None
        recovered = await client.post("/api/drop-workers/twitch-miner/start")
        assert recovered.status_code == 200
        assert recovered.json()["status"] == "running"
        assert recovered.json()["last_error"] is None
        assert recovered.json()["container_id"] == cid


async def test_drop_worker_live_status_sync_and_degraded_docker(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    write_workers(settings, [twitch_worker()])
    async with open_app(settings) as (app, client, fake):
        started = (await client.post("/api/drop-workers/twitch-miner/start")).json()
        cid = started["container_id"]

        fake.mark_exited(cid, 137)
        worker = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert worker["status"] == "failed"
        assert worker["last_error"] == "Container exited with code 137"
        assert worker["running"] is False
        assert worker["docker_status"] == "exited"
        assert worker["exit_code"] == 137
        assert worker["uptime_seconds"] is None
        assert worker["memory_usage_bytes"] is None
        failed_list = await client.get("/api/drop-workers", params={"status": "failed"})
        assert failed_list.json()["total"] == 1
        running_list = await client.get("/api/drop-workers", params={"status": "running"})
        assert running_list.json()["total"] == 0

        restarted = await client.post("/api/drop-workers/twitch-miner/start")
        assert restarted.status_code == 200
        assert restarted.json()["container_id"] == cid
        assert restarted.json()["status"] == "running"

        fake.memory_usage_bytes = 777
        fake.memory_limit_bytes = 888
        stats_ok = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert stats_ok["memory_usage_bytes"] == 777
        assert stats_ok["memory_limit_bytes"] == 888

        fake.stats_error = DockerError("stats unavailable")
        no_stats = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert no_stats["running"] is True
        assert no_stats["memory_usage_bytes"] is None
        assert no_stats["memory_limit_bytes"] is None
        fake.stats_error = None

        fake.inspect_error = DockerError("proxy down")
        unavailable = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert unavailable["docker_status"] == "unavailable"
        assert unavailable["running"] is False
        assert unavailable["status"] == "running"
        assert unavailable["last_error"] is None
        listed = await client.get("/api/drop-workers")
        assert listed.status_code == 200
        assert listed.json()["items"][0]["docker_status"] == "unavailable"


async def test_drop_worker_config_missing_means_no_workers(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with open_app(settings) as (app, client, fake):
        listing = await client.get("/api/drop-workers")
        assert listing.status_code == 200
        assert listing.json() == {"items": [], "total": 0, "limit": 50, "offset": 0}
        assert app.state.drop_workers.definitions == {}
        assert fake.created == []


async def test_startup_reconcile_reuses_running_container_and_restarts_exited(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, reconcile_on_startup=True)
    write_workers(settings, [twitch_worker()])
    fake = FakeDocker()
    async with open_app(settings, docker=fake) as (app, client, _):
        started = (await client.post("/api/drop-workers/twitch-miner/start")).json()
        cid = started["container_id"]
        assert fake.started == [cid]

    # Restart with the container still running: it is adopted and not restarted.
    async with open_app(settings, docker=fake) as (app, client, _):
        worker = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert worker["container_id"] == cid
        assert worker["status"] == "running"
        assert worker["desired_state"] == "running"
        assert worker["running"] is True
        assert fake.started == [cid]
        assert len(fake.created) == 1

    # Restart after the container died: desired_state=running restores it.
    fake.mark_exited(cid, 1)
    async with open_app(settings, docker=fake) as (app, client, _):
        worker = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert worker["container_id"] == cid
        assert worker["status"] == "running"
        assert worker["desired_state"] == "running"
        assert worker["running"] is True
        assert fake.started == [cid, cid]
        assert len(fake.created) == 1


async def test_startup_reconcile_enforces_desired_stopped_and_removes_stale_workers(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, reconcile_on_startup=True)
    write_workers(settings, [twitch_worker()])
    fake = FakeDocker()
    async with open_app(settings, docker=fake) as (app, client, _):
        started = (await client.post("/api/drop-workers/twitch-miner/start")).json()
        cid = started["container_id"]

    # Simulate a crash during stop: DB says stopped but the container is still running.
    with sqlite3.connect(settings.db_path, timeout=5) as db:
        db.execute(
            "UPDATE drop_workers SET status = 'stopped', desired_state = 'stopped' WHERE id = ?",
            ("twitch-miner",),
        )
        db.commit()
    async with open_app(settings, docker=fake) as (app, client, _):
        worker = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert worker["status"] == "stopped"
        assert worker["desired_state"] == "stopped"
        assert worker["running"] is False
        assert worker["container_id"] == cid
        assert fake.stopped == [{"container_id": cid, "timeout": 30}]

    # Removing the worker from config deletes its row and container on startup reconcile.
    write_workers(settings, [])
    async with open_app(settings, docker=fake) as (app, client, _):
        listing = await client.get("/api/drop-workers")
        assert listing.json()["total"] == 0
        assert cid in fake.removed
        assert cid not in fake.containers


async def test_extra_folders_and_ports_reach_the_container(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    worker = with_ports({})
    worker["extra_mounts"] = [
        {"host_path": "/host/cache/", "container_path": "/app/cache"},
        {"host_path": "/host/themes", "container_path": "/app/themes", "read_only": True},
    ]
    write_workers(settings, [worker, kick_worker()])
    async with open_app(settings) as (_, client, fake):
        started = (await client.post("/api/drop-workers/twitch-miner/start")).json()
        assert fake.created[0]["extra_mounts"] == [
            BindMount("/host/cache", "/app/cache"),
            BindMount("/host/themes", "/app/themes", read_only=True),
        ]
        assert fake.created[0]["ports"] == [PublishedPort("127.0.0.1", 5800, 8080)]
        assert started["web_page"] == {"host_ip": "127.0.0.1", "port": 5800}
        kick = (await client.get("/api/drop-workers/kick-miner")).json()
        assert kick["web_page"] is None


async def test_changed_config_recreates_the_container_on_startup(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, reconcile_on_startup=True)
    write_workers(settings, [twitch_worker()])
    fake = FakeDocker()
    async with open_app(settings, docker=fake) as (_, client, _):
        old = (await client.post("/api/drop-workers/twitch-miner/start")).json()["container_id"]

    write_workers(settings, [with_ports({})])
    async with open_app(settings, docker=fake) as (_, client, _):
        worker = (await client.get("/api/drop-workers/twitch-miner")).json()
        assert worker["running"] is True
        assert worker["container_id"] != old
        assert worker["restart_needed"] is False
        assert fake.stopped == [{"container_id": old, "timeout": 30}]
        assert fake.removed == [old]
        assert fake.created[-1]["ports"] == [PublishedPort("127.0.0.1", 5800, 8080)]


async def test_failed_pull_keeps_the_outdated_container(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, reconcile_on_startup=True)
    write_workers(settings, [twitch_worker()])
    fake = FakeDocker()
    async with open_app(settings, docker=fake) as (_, client, _):
        old = (await client.post("/api/drop-workers/twitch-miner/start")).json()["container_id"]

    write_workers(settings, [twitch_worker(image="worker:missing")])
    fake.ensure_image_error = DockerError("image pull denied")
    async with open_app(settings, docker=fake):
        assert fake.removed == []
        assert fake.containers[old]["running"] is True


async def test_foreign_container_with_the_same_name_is_not_removed(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    write_workers(settings, [twitch_worker()])
    fake = FakeDocker()
    foreign = fake.create_container(
        name="dewcatcher-drop-twitch-miner",
        image="other",
        command=None,
        environment={},
        host_data_path="/host/other",
        network="dewcatcher_net",
        labels={},
    )
    async with open_app(settings, docker=fake) as (_, client, _):
        started = (await client.post("/api/drop-workers/twitch-miner/start")).json()
        assert started["container_id"] == foreign
        assert fake.removed == []
