from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import create_app
from tests.conftest import FakeDocker, make_settings


class FakeUpstream:
    def __init__(self, initial: list[bytes] | None = None) -> None:
        self.sent: list[bytes | str] = []
        self.closed = False
        self.queue: asyncio.Queue[bytes | str] = asyncio.Queue()
        for item in initial or []:
            self.queue.put_nowait(item)

    async def send(self, data: bytes | str) -> None:
        self.sent.append(data)
        await self.queue.put(data)

    async def recv(self) -> bytes | str:
        return await self.queue.get()

    async def close(self) -> None:
        self.closed = True


def _wait_for(predicate: Any, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met in time")


def test_vnc_proxy_rejects_unknown_inactive_expired_and_unavailable_sessions(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    fake_docker = FakeDocker()
    calls: list[dict[str, Any]] = []

    async def connector(uri: str, **kwargs: Any) -> FakeUpstream:
        calls.append({"uri": uri, **kwargs})
        return FakeUpstream()

    app = create_app(settings=settings, docker_backend=fake_docker, vnc_connector=connector)
    with TestClient(app) as client:
        with client.websocket_connect("/vnc/missing/websockify") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4404
        assert calls == []

        expired = client.post("/api/stores/steam/login").json()
        with sqlite3.connect(settings.db_path, timeout=5) as db:
            db.execute(
                "UPDATE auth_sessions SET expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00.000Z", expired["id"]),
            )
            db.commit()
        with client.websocket_connect(f"/vnc/{expired['id']}/websockify") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4409

        closed = client.post("/api/stores/epic/login").json()
        close_response = client.delete(f"/api/auth-sessions/{closed['id']}")
        assert close_response.status_code == 200
        with client.websocket_connect(f"/vnc/{closed['id']}/websockify") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4409

        stopped = client.post("/api/stores/gog/login").json()
        fake_docker.stop_container(stopped["container_id"], 10)
        with client.websocket_connect(f"/vnc/{stopped['id']}/websockify") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4502

        no_network = client.post("/api/stores/prime/login").json()
        fake_docker.containers[no_network["container_id"]]["network_ips"] = {}
        with client.websocket_connect(f"/vnc/{no_network['id']}/websockify") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4502
        assert calls == []


def test_vnc_proxy_reports_upstream_connection_failure(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    fake_docker = FakeDocker()

    async def connector(uri: str, **kwargs: Any) -> FakeUpstream:
        raise OSError("connection refused")

    app = create_app(settings=settings, docker_backend=fake_docker, vnc_connector=connector)
    with TestClient(app) as client:
        session = client.post("/api/stores/steam/login").json()
        with client.websocket_connect(f"/vnc/{session['id']}/websockify") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_bytes()
            assert exc_info.value.code == 4502
            assert exc_info.value.reason == "Could not connect to login container"


def test_vnc_proxy_bridges_binary_and_text_frames_with_subprotocol(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    fake_docker = FakeDocker()
    calls: list[dict[str, Any]] = []
    upstreams: list[FakeUpstream] = []

    async def connector(uri: str, **kwargs: Any) -> FakeUpstream:
        calls.append({"uri": uri, **kwargs})
        upstream = FakeUpstream(initial=[b"welcome"] if len(calls) == 1 else [])
        upstreams.append(upstream)
        return upstream

    app = create_app(settings=settings, docker_backend=fake_docker, vnc_connector=connector)
    with TestClient(app) as client:
        session = client.post("/api/stores/steam/login").json()
        path = f"/vnc/{session['id']}/websockify"
        with client.websocket_connect(path, subprotocols=["binary"]) as ws:
            assert ws.accepted_subprotocol == "binary"
            assert ws.receive_bytes() == b"welcome"
            ws.send_bytes(b"\x00\x01hello")
            assert ws.receive_bytes() == b"\x00\x01hello"
            ws.send_text("text-frame")
            assert ws.receive_text() == "text-frame"
        _wait_for(lambda: upstreams and upstreams[0].closed)
        assert calls == [
            {
                "uri": "ws://172.30.0.1:7080/websockify",
                "subprotocols": ["binary"],
                "open_timeout": settings.vnc_connect_timeout_seconds,
            }
        ]
        assert upstreams[0].sent == [b"\x00\x01hello", "text-frame"]

        second = client.post("/api/stores/epic/login").json()
        second_path = f"/vnc/{second['id']}/websockify"
        with client.websocket_connect(second_path) as ws:
            assert ws.accepted_subprotocol is None
            ws.send_bytes(b"abc")
            assert ws.receive_bytes() == b"abc"
        _wait_for(lambda: len(upstreams) > 1 and upstreams[1].closed)
        assert calls[1]["subprotocols"] is None
        assert calls[1]["uri"] == "ws://172.30.0.2:7080/websockify"
