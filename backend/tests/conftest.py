from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.main import create_app
from app.services.docker_client import BindMount, ContainerInfo, ContainerStats, PublishedPort


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class FakeDocker:
    """In-memory DockerBackend used by API and runner tests."""

    def __init__(self) -> None:
        self.images: set[str] = set()
        self.pulled: list[str] = []
        self.created: list[dict[str, Any]] = []
        self.started: list[str] = []
        self.stopped: list[dict[str, Any]] = []
        self.removed: list[str] = []
        self.probed: list[tuple[str, int, float]] = []
        self.containers: dict[str, dict[str, Any]] = {}
        self.cleaned_labels: list[dict[str, str]] = []
        self.cleanup_returns: list[str] = []
        self.cleanup_error: Exception | None = None
        self.log_chunks: list[bytes] = []
        self.exit_code: int = 0
        self.ensure_image_error: Exception | None = None
        self.create_error: Exception | None = None
        self.start_error: Exception | None = None
        self.stop_error: Exception | None = None
        self.wait_error: Exception | None = None
        self.stream_error: Exception | None = None
        self.inspect_error: Exception | None = None
        self.stats_error: Exception | None = None
        self.probe_ready: bool = True
        self.memory_usage_bytes: int | None = 128 * 1024 * 1024
        self.memory_limit_bytes: int | None = 512 * 1024 * 1024
        self.stream_gate: threading.Event | None = None
        self.stream_started = threading.Event()
        self.removed_images: list[str] = []
        self.updated_images: list[str] = []
        self.replaced_image: str | None = None
        self.update_error: Exception | None = None
        # Contents of FGC's claim database, when the container has one.
        self.fgc_database: bytes | None = None
        self.read_error: Exception | None = None
        self.mount_sources: dict[str, str] = {}
        self._next_id = 0

    def ensure_image(self, image: str) -> bool:
        if self.ensure_image_error is not None:
            raise self.ensure_image_error
        if image in self.images:
            return False
        self.images.add(image)
        self.pulled.append(image)
        return True

    def update_image(self, image: str) -> str | None:
        if self.update_error is not None:
            raise self.update_error
        self.images.add(image)
        self.updated_images.append(image)
        return self.replaced_image

    def remove_image(self, image_id: str) -> None:
        self.removed_images.append(image_id)

    def read_file(self, container_id: str, path: str) -> bytes | None:
        assert container_id in self.containers, "the container was already removed"
        assert path == "/fgc/data/fgc.db"
        if self.read_error is not None:
            raise self.read_error
        return self.fgc_database

    def mount_source(self, container_ref: str, container_path: str) -> str | None:
        return self.mount_sources.get(container_path)

    def create_container(
        self,
        *,
        name: str,
        image: str,
        command: list[str] | None,
        environment: dict[str, str],
        host_data_path: str,
        network: str,
        labels: dict[str, str],
        data_mount_path: str = "/fgc/data",
        tty: bool = True,
        init: bool = False,
        shm_size: int | None = None,
        stop_timeout: int | None = None,
        extra_mounts: Sequence[BindMount] = (),
        ports: Sequence[PublishedPort] = (),
        run_as: str | None = None,
        tmpfs: dict[str, str] | None = None,
        seccomp_profile: str | None = None,
    ) -> str:
        if self.create_error is not None:
            raise self.create_error
        self._next_id += 1
        container_id = f"cid-{self._next_id:06d}"
        self.created.append(
            {
                "id": container_id,
                "name": name,
                "image": image,
                "command": command,
                "environment": environment,
                "host_data_path": host_data_path,
                "data_mount_path": data_mount_path,
                "network": network,
                "labels": labels,
                "tty": tty,
                "init": init,
                "shm_size": shm_size,
                "stop_timeout": stop_timeout,
                "extra_mounts": list(extra_mounts),
                "ports": list(ports),
                "run_as": run_as,
                "tmpfs": tmpfs,
                "seccomp_profile": seccomp_profile,
            }
        )
        self.containers[container_id] = {
            "id": container_id,
            "name": name,
            "image": image,
            "status": "created",
            "running": False,
            "exit_code": None,
            "started_at": None,
            "finished_at": None,
            "labels": dict(labels),
            "network_ips": {network: f"172.30.0.{self._next_id}"},
        }
        return container_id

    def start_container(self, container_id: str) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started.append(container_id)
        state = self.containers.get(container_id)
        if state is not None:
            state["running"] = True
            state["status"] = "running"
            state["exit_code"] = None
            state["started_at"] = _utc_now()
            state["finished_at"] = None

    def stop_container(self, container_id: str, timeout: int = 10) -> None:
        if self.stop_error is not None:
            raise self.stop_error
        self.stopped.append({"container_id": container_id, "timeout": timeout})
        if self.stream_gate is not None:
            self.stream_gate.set()
        state = self.containers.get(container_id)
        if state is not None and state["running"]:
            state["running"] = False
            state["status"] = "exited"
            state["exit_code"] = 0
            state["finished_at"] = _utc_now()

    def mark_exited(self, container_id: str, exit_code: int = 1) -> None:
        state = self.containers[container_id]
        state["running"] = False
        state["status"] = "exited"
        state["exit_code"] = exit_code
        state["finished_at"] = _utc_now()

    def stream_logs(self, container_id: str) -> Iterator[bytes]:
        self.stream_started.set()
        if self.stream_gate is not None:
            self.stream_gate.wait(timeout=10)
        if self.stream_error is not None:
            raise self.stream_error
        yield from self.log_chunks

    def wait_container(self, container_id: str) -> int:
        if self.wait_error is not None:
            raise self.wait_error
        return self.exit_code

    def remove_container(self, container_id: str) -> None:
        self.removed.append(container_id)
        self.containers.pop(container_id, None)

    def cleanup_managed_containers(self, labels: dict[str, str]) -> list[str]:
        self.cleaned_labels.append(dict(labels))
        if self.cleanup_error is not None:
            raise self.cleanup_error
        return list(self.cleanup_returns)

    def inspect_container(self, container_ref: str) -> ContainerInfo | None:
        if self.inspect_error is not None:
            raise self.inspect_error
        ref = container_ref.lstrip("/")
        state = self.containers.get(ref)
        if state is None:
            for candidate in self.containers.values():
                if candidate["name"] == ref:
                    state = candidate
                    break
        if state is None:
            return None
        return ContainerInfo(
            id=state["id"],
            name=state["name"],
            status=state["status"],
            running=bool(state["running"]),
            exit_code=state["exit_code"],
            started_at=state["started_at"],
            finished_at=state["finished_at"],
            labels=dict(state["labels"]),
            network_ips=dict(state["network_ips"]),
        )

    def container_stats(self, container_id: str) -> ContainerStats | None:
        if self.stats_error is not None:
            raise self.stats_error
        state = self.containers.get(container_id)
        if state is None or not state["running"]:
            return None
        return ContainerStats(
            memory_usage_bytes=self.memory_usage_bytes,
            memory_limit_bytes=self.memory_limit_bytes,
        )

    def probe_tcp(self, host: str, port: int, timeout: float = 0.5) -> bool:
        self.probed.append((host, port, timeout))
        return self.probe_ready


@dataclass
class Harness:
    app: FastAPI
    client: httpx.AsyncClient
    docker: FakeDocker
    settings: Settings
    tmp_path: Path


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "data_dir": tmp_path / "data",
        "logs_dir": tmp_path / "logs",
        "host_fgc_data_path": str(tmp_path / "fgc-data"),
        "fgc_env_file": tmp_path / "fgc.env",
        "drop_workers_file": tmp_path / "drop_workers.json",
        "auth_enabled": False,
        "scheduler_enabled": False,
        "reconcile_on_startup": False,
        "static_dir": tmp_path / "static",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
async def harness(settings: Settings, tmp_path: Path) -> AsyncIterator[Harness]:
    fake_docker = FakeDocker()
    app = create_app(settings=settings, docker_backend=fake_docker)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield Harness(
                app=app,
                client=client,
                docker=fake_docker,
                settings=settings,
                tmp_path=tmp_path,
            )


TERMINAL_RUN_STATUSES = {"succeeded", "needs_auth", "failed", "cancelled"}


async def wait_until(
    predicate: Callable[[], bool],
    timeout: float = 5.0,
    message: str = "condition was not met in time",
) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(message)


async def wait_for_run(
    client: httpx.AsyncClient,
    run_id: str,
    timeout: float = 5.0,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last: dict[str, Any] | None = None
    while loop.time() < deadline:
        response = await client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        last = response.json()
        if last["status"] in TERMINAL_RUN_STATUSES:
            return last
        await asyncio.sleep(0.01)
    raise AssertionError(f"Run {run_id} did not finish in time; last state: {last}")


async def wait_for_unlock(app: FastAPI, store_id: str, timeout: float = 5.0) -> None:
    await wait_until(
        lambda: not app.state.locks.is_locked(store_id),
        timeout=timeout,
        message=f"Store lock for {store_id} was not released",
    )
