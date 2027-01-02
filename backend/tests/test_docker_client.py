from __future__ import annotations

import io
import socket
import tarfile
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import docker
import pytest
from docker.errors import ImageNotFound, NotFound

from app.services.docker_client import BindMount, DockerError, DockerManager, PublishedPort


class FakeLogStream:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = chunks
        self.closed = False

    def __iter__(self) -> Iterator[Any]:
        yield from self._chunks

    def close(self) -> None:
        self.closed = True


class FakeContainer:
    def __init__(self, container_id: str, name: str | None = None) -> None:
        self.id = container_id
        self.name = name or container_id
        self.started = False
        self.removed = False
        self.files: dict[str, bytes] = {}
        self.remove_calls: list[dict[str, Any]] = []
        self.stop_calls: list[dict[str, Any]] = []
        self.logs_calls: list[dict[str, Any]] = []
        self.stats_calls: list[dict[str, Any]] = []
        self.log_stream = FakeLogStream([b"hello\n"])
        self.wait_result: Any = {"StatusCode": 0}
        self.stats_result: Any = {
            "memory_stats": {"usage": 1234, "limit": 5678},
        }
        self.attrs: dict[str, Any] = {
            "Id": container_id,
            "Name": f"/{self.name}",
            "State": {
                "Status": "running",
                "Running": True,
                "ExitCode": 0,
                "StartedAt": "2026-01-02T03:04:05.123456789Z",
                "FinishedAt": "0001-01-01T00:00:00Z",
            },
            "Config": {"Labels": {"dewcatcher.managed": "true"}},
            "NetworkSettings": {
                "Networks": {
                    "dewcatcher_net": {"IPAddress": "172.30.0.5"},
                    "docker_proxy": {"IPAddress": "172.31.0.2"},
                }
            },
        }
        self.logs_error: Exception | None = None
        self.start_error: Exception | None = None
        self.stop_error: Exception | None = None
        self.stats_error: Exception | None = None
        self.wait_error: Exception | None = None
        self.remove_error: Exception | None = None

    def get_archive(self, path: str) -> tuple[Iterator[bytes], dict[str, Any]]:
        if path not in self.files:
            raise NotFound(f"no such file: {path}")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            member = tarfile.TarInfo(path.rsplit("/", 1)[-1])
            member.size = len(self.files[path])
            archive.addfile(member, io.BytesIO(self.files[path]))
        data = buffer.getvalue()
        return iter([data[:100], data[100:]]), {}

    def start(self) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started = True

    def stop(self, **kwargs: Any) -> None:
        self.stop_calls.append(kwargs)
        if self.stop_error is not None:
            raise self.stop_error

    def logs(self, **kwargs: Any) -> FakeLogStream:
        self.logs_calls.append(kwargs)
        if self.logs_error is not None:
            raise self.logs_error
        return self.log_stream

    def stats(self, **kwargs: Any) -> Any:
        self.stats_calls.append(kwargs)
        if self.stats_error is not None:
            raise self.stats_error
        return self.stats_result

    def wait(self) -> Any:
        if self.wait_error is not None:
            raise self.wait_error
        return self.wait_result

    def remove(self, **kwargs: Any) -> None:
        self.remove_calls.append(kwargs)
        if self.remove_error is not None:
            raise self.remove_error
        self.removed = True


class FakeImages:
    def __init__(self) -> None:
        self.present: set[str] = set()
        self.pulled: list[str] = []
        self.get_error: Exception | None = None
        self.pull_error: Exception | None = None
        self.remove_error: Exception | None = None
        self.removed: list[str] = []
        self.ids: dict[str, str] = {}
        self.newest: dict[str, str] = {}

    def remove(self, image_id: str) -> None:
        if self.remove_error is not None:
            raise self.remove_error
        self.removed.append(image_id)

    def get(self, image: str) -> SimpleNamespace:
        if self.get_error is not None:
            raise self.get_error
        if image not in self.present:
            raise ImageNotFound(f"no such image: {image}")
        return SimpleNamespace(id=self.ids.get(image, image))

    def pull(self, image: str) -> SimpleNamespace:
        if self.pull_error is not None:
            raise self.pull_error
        self.pulled.append(image)
        self.present.add(image)
        self.ids[image] = self.newest.get(image, image)
        return SimpleNamespace(id=self.ids[image])


class FakeContainers:
    def __init__(self) -> None:
        self.by_id: dict[str, FakeContainer] = {}
        self.create_calls: list[dict[str, Any]] = []
        self.list_calls: list[dict[str, Any]] = []
        self.create_error: Exception | None = None
        self.list_error: Exception | None = None
        self.get_error: Exception | None = None
        self.list_result: list[FakeContainer] = []
        self._next_id = 0

    def create(self, **kwargs: Any) -> FakeContainer:
        self.create_calls.append(kwargs)
        if self.create_error is not None:
            raise self.create_error
        self._next_id += 1
        container = FakeContainer(kwargs.get("name", f"container-{self._next_id}"))
        self.by_id[container.id] = container
        return container

    def get(self, container_id: str) -> FakeContainer:
        if self.get_error is not None:
            raise self.get_error
        try:
            return self.by_id[container_id]
        except KeyError as exc:
            raise NotFound(f"no such container: {container_id}") from exc

    def list(self, **kwargs: Any) -> list[FakeContainer]:
        self.list_calls.append(kwargs)
        if self.list_error is not None:
            raise self.list_error
        return self.list_result


class FakeAPI:
    def __init__(self, containers: FakeContainers) -> None:
        self.containers = containers
        self.create_calls: list[dict[str, Any]] = []
        self.host_config_calls: list[dict[str, Any]] = []
        self.networking_config_calls: list[dict[str, Any]] = []
        self.create_error: Exception | None = None
        self._next_id = 0

    def create_host_config(self, **kwargs: Any) -> dict[str, Any]:
        self.host_config_calls.append(dict(kwargs))
        return {"HostConfig": kwargs}

    def create_endpoint_config(self) -> dict[str, Any]:
        return {}

    def create_networking_config(self, config: dict[str, Any]) -> dict[str, Any]:
        self.networking_config_calls.append(config)
        return {"EndpointsConfig": config}

    def create_container(self, **kwargs: Any) -> dict[str, Any]:
        self.create_calls.append(kwargs)
        if self.create_error is not None:
            raise self.create_error
        self._next_id += 1
        container_id = f"cid-created-{self._next_id}"
        self.containers.by_id[container_id] = FakeContainer(container_id, kwargs.get("name"))
        return {"Id": container_id, "Warnings": []}


class FakeDockerClient:
    def __init__(self) -> None:
        self.containers = FakeContainers()
        self.images = FakeImages()
        self.api = FakeAPI(self.containers)
        self.from_env_kwargs: dict[str, Any] = {}


def install_fake_docker(
    monkeypatch: pytest.MonkeyPatch,
    clients: list[FakeDockerClient] | None = None,
) -> list[FakeDockerClient]:
    created: list[FakeDockerClient] = clients if clients is not None else []

    def fake_from_env(**kwargs: Any) -> FakeDockerClient:
        client = FakeDockerClient()
        client.from_env_kwargs = kwargs
        created.append(client)
        return client

    monkeypatch.setattr(docker, "from_env", fake_from_env)
    return created


def test_constructor_uses_explicit_api_version_and_split_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients = install_fake_docker(monkeypatch)
    DockerManager(api_version="1.44", timeout=30)

    assert len(clients) == 2
    assert clients[0].from_env_kwargs == {"version": "1.44", "timeout": 30}
    assert clients[1].from_env_kwargs == {"version": "1.44", "timeout": (30, None)}


def test_init_failure_defers_error_to_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_from_env(**kwargs: Any) -> Any:
        raise docker.errors.DockerException("socket unavailable")

    monkeypatch.setattr(docker, "from_env", failing_from_env)
    manager = DockerManager()

    with pytest.raises(DockerError, match="initialization failed"):
        manager.ensure_image("example/image:latest")
    with pytest.raises(DockerError, match="initialization failed"):
        manager.cleanup_managed_containers({"dewcatcher.managed": "true"})


def test_ensure_image_lazily_pulls(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    images = clients[0].images

    assert manager.ensure_image("example/image:latest") is True
    assert manager.ensure_image("example/image:latest") is False
    assert images.pulled == ["example/image:latest"]

    images.pull_error = RuntimeError("registry error")
    with pytest.raises(DockerError, match="Failed to pull image"):
        manager.ensure_image("example/other:latest")


def test_update_image_reports_the_replaced_one(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    images = clients[0].images
    name = "example/image:latest"

    images.newest[name] = "sha256:one"
    assert manager.update_image(name) is None
    assert manager.update_image(name) is None
    images.newest[name] = "sha256:two"
    assert manager.update_image(name) == "sha256:one"

    images.pull_error = RuntimeError("offline")
    with pytest.raises(DockerError, match="Failed to update image"):
        manager.update_image(name)

    manager.remove_image("sha256:one")
    assert images.removed == ["sha256:one"]
    images.remove_error = ImageNotFound("gone")
    manager.remove_image("sha256:one")
    images.remove_error = RuntimeError("in use")
    with pytest.raises(DockerError, match="Failed to remove image"):
        manager.remove_image("sha256:one")


def test_read_file_copies_one_file_out(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    container = FakeContainer("cid")
    container.files["/fgc/data/fgc.db"] = b"x" * 5000
    clients[0].containers.by_id["cid"] = container

    assert manager.read_file("cid", "/fgc/data/fgc.db") == b"x" * 5000
    assert manager.read_file("cid", "/missing") is None
    clients[0].containers.get_error = RuntimeError("proxy down")
    with pytest.raises(DockerError, match="Failed to read"):
        manager.read_file("cid", "/fgc/data/fgc.db")


def test_create_start_stream_wait_and_remove(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    main_client, stream_client = clients

    container_id = manager.create_container(
        name="dewcatcher-fgc-run1",
        image="example/image:latest",
        command=["python3", "main.py", "--once"],
        environment={"STORES": "steam"},
        host_data_path="/host/fgc-data",
        network="dewcatcher_net",
        labels={"dewcatcher.managed": "true"},
    )
    assert container_id == "dewcatcher-fgc-run1"
    create_call = main_client.containers.create_calls[0]
    assert create_call == {
        "image": "example/image:latest",
        "name": "dewcatcher-fgc-run1",
        "command": ["python3", "main.py", "--once"],
        "environment": {"STORES": "steam"},
        "volumes": {"/host/fgc-data": {"bind": "/fgc/data", "mode": "rw"}},
        "network": "dewcatcher_net",
        "labels": {"dewcatcher.managed": "true"},
        "tty": True,
        "stdin_open": False,
    }
    assert "auto_remove" not in create_call
    assert "ports" not in create_call
    assert main_client.api.create_calls == []

    container = main_client.containers.by_id[container_id]
    stream_container = FakeContainer(container_id)
    stream_container.log_stream = FakeLogStream([b"line one\n", "line two\n"])
    stream_container.wait_result = {"StatusCode": 7}
    stream_client.containers.by_id[container_id] = stream_container

    manager.start_container(container_id)
    assert container.started

    chunks = list(manager.stream_logs(container_id))
    assert chunks == [b"line one\n", b"line two\n"]
    assert stream_container.logs_calls == [{"stream": True, "follow": True}]
    assert stream_container.log_stream.closed

    stream_container.wait_result = {"StatusCode": 7}
    assert manager.wait_container(container_id) == 7
    stream_container.wait_result = 4
    assert manager.wait_container(container_id) == 4

    manager.remove_container(container_id)
    assert container.remove_calls == [{"force": True}]
    assert container.removed

    manager.remove_container("missing")
    bad_id = "bad"
    bad_container = FakeContainer(bad_id)
    bad_container.remove_error = RuntimeError("cannot remove")
    main_client.containers.by_id[bad_id] = bad_container
    with pytest.raises(DockerError, match="Failed to remove"):
        manager.remove_container(bad_id)


def test_create_container_optional_options(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    main_client = clients[0]

    manager.create_container(
        name="dewcatcher-drop-twitch",
        image="worker:latest",
        command=None,
        environment={"TZ": "UTC"},
        host_data_path="/host/worker",
        network="dewcatcher_net",
        labels={"dewcatcher.kind": "drop_worker"},
        data_mount_path="/data",
        tty=False,
        init=True,
        shm_size=256 * 1024 * 1024,
        stop_timeout=30,
    )
    create_call = main_client.api.create_calls[0]
    assert create_call["command"] is None
    assert create_call["volumes"] == ["/data"]
    assert create_call["tty"] is False
    assert create_call["stop_timeout"] == 30
    assert create_call["host_config"] == {
        "HostConfig": {
            "binds": ["/host/worker:/data:rw"],
            "network_mode": "dewcatcher_net",
            "init": True,
            "shm_size": 256 * 1024 * 1024,
        }
    }

    main_client.api.create_error = RuntimeError("create failed")
    with pytest.raises(DockerError, match="Failed to create container: create failed"):
        manager.create_container(
            name="n",
            image="i",
            command=["c"],
            environment={},
            host_data_path="/h",
            network="dewcatcher_net",
            labels={},
            stop_timeout=10,
        )


def test_create_container_run_as_drops_rights(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    DockerManager().create_container(
        name="dewcatcher-miner",
        image="miner:1",
        command=None,
        environment={},
        host_data_path="/host/miner",
        network="dewcatcher_net",
        labels={},
        data_mount_path="/data",
        run_as="1000:1000",
    )
    create_call = clients[0].api.create_calls[0]
    assert create_call["user"] == "1000:1000"
    assert create_call["host_config"]["HostConfig"] == {
        "binds": ["/host/miner:/data:rw"],
        "network_mode": "dewcatcher_net",
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "restart_policy": {"Name": "unless-stopped"},
    }


def test_create_container_passes_tmpfs_and_seccomp(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    DockerManager().create_container(
        name="dewcatcher-daily-claimer",
        image="daily:1",
        command=None,
        environment={},
        host_data_path="/host/daily",
        network="dewcatcher_net",
        labels={},
        run_as="1000:1000",
        tmpfs={"/tmp": "size=1m"},
        seccomp_profile="{}",
    )
    host_config = clients[0].api.create_calls[0]["host_config"]["HostConfig"]
    assert host_config["tmpfs"] == {"/tmp": "size=1m"}
    assert host_config["security_opt"] == ["no-new-privileges:true", "seccomp={}"]


def test_mount_source(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    container = FakeContainer("cid-own")
    container.attrs["Mounts"] = [{"Source": "/srv/data", "Destination": "/app/data"}]
    clients[0].containers.by_id["cid-own"] = container
    assert manager.mount_source("cid-own", "/app/data") == "/srv/data"
    assert manager.mount_source("cid-own", "/app/logs") is None
    assert manager.mount_source("unknown", "/app/data") is None


def test_create_container_login_uses_low_level_api_for_stop_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    main_client = clients[0]

    container_id = manager.create_container(
        name="dewcatcher-fgc-login-1",
        image="example/image:latest",
        command=["bash", "-c", "echo login"],
        environment={"VNC_PASSWORD": "secret"},
        host_data_path="/host/fgc-data",
        network="dewcatcher_net",
        labels={"dewcatcher.kind": "login"},
        tty=True,
        stop_timeout=10,
    )
    assert container_id == "cid-created-1"
    assert main_client.containers.create_calls == []
    create_call = main_client.api.create_calls[0]
    assert create_call["volumes"] == ["/fgc/data"]
    assert create_call["tty"] is True
    assert create_call["stop_timeout"] == 10
    assert create_call["host_config"] == {
        "HostConfig": {
            "binds": ["/host/fgc-data:/fgc/data:rw"],
            "network_mode": "dewcatcher_net",
        }
    }
    assert create_call["networking_config"] == {"EndpointsConfig": {"dewcatcher_net": {}}}


def test_stop_inspect_stats_and_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    main_client = clients[0]

    container = FakeContainer("cid-inspect")
    main_client.containers.by_id["cid-inspect"] = container

    manager.stop_container("cid-inspect", timeout=7)
    assert container.stop_calls == [{"timeout": 7}]
    manager.stop_container("missing", timeout=3)

    container.stop_error = RuntimeError("stop failed")
    with pytest.raises(DockerError, match="Failed to stop container"):
        manager.stop_container("cid-inspect")
    container.stop_error = None

    info = manager.inspect_container("cid-inspect")
    assert info is not None
    assert info.id == "cid-inspect"
    assert info.name == "cid-inspect"
    assert info.status == "running"
    assert info.running is True
    assert info.exit_code == 0
    assert info.started_at == "2026-01-02T03:04:05.123456789Z"
    assert info.finished_at is None
    assert info.labels == {"dewcatcher.managed": "true"}
    assert info.network_ips == {"dewcatcher_net": "172.30.0.5", "docker_proxy": "172.31.0.2"}

    assert manager.inspect_container("missing") is None
    main_client.containers.get_error = RuntimeError("daemon broken")
    with pytest.raises(DockerError, match="Failed to inspect container"):
        manager.inspect_container("cid-inspect")
    main_client.containers.get_error = None

    stats = manager.container_stats("cid-inspect")
    assert stats is not None
    assert stats.memory_usage_bytes == 1234
    assert stats.memory_limit_bytes == 5678
    assert container.stats_calls == [{"stream": False, "one_shot": True}]

    container.attrs["State"]["Running"] = False
    assert manager.container_stats("cid-inspect") is None
    container.attrs["State"]["Running"] = True
    container.stats_error = RuntimeError("stats failed")
    with pytest.raises(DockerError, match="Failed to read stats"):
        manager.container_stats("cid-inspect")

    class DummyConnection:
        def __enter__(self) -> DummyConnection:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    calls: list[tuple[tuple[str, int], float]] = []

    def fake_create_connection(address: tuple[str, int], timeout: float) -> DummyConnection:
        calls.append((address, timeout))
        return DummyConnection()

    monkeypatch.setattr(socket, "create_connection", fake_create_connection)
    assert manager.probe_tcp("172.30.0.5", 7080, timeout=0.25) is True
    assert calls == [(("172.30.0.5", 7080), 0.25)]

    def failing_create_connection(address: tuple[str, int], timeout: float) -> Any:
        raise OSError("connection refused")

    monkeypatch.setattr(socket, "create_connection", failing_create_connection)
    assert manager.probe_tcp("172.30.0.5", 7080) is False


def test_operation_errors_are_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    main_client, stream_client = clients

    main_client.containers.create_error = RuntimeError("create failed")
    with pytest.raises(DockerError, match="Failed to create FGC container: create failed"):
        manager.create_container(
            name="n",
            image="i",
            command=["c"],
            environment={},
            host_data_path="/h",
            network="n",
            labels={},
        )

    container = FakeContainer("cid")
    container.start_error = RuntimeError("start failed")
    main_client.containers.by_id["cid"] = container
    with pytest.raises(DockerError, match="Failed to start container"):
        manager.start_container("cid")

    with pytest.raises(DockerError, match="Failed to look up container"):
        manager.start_container("missing")

    stream_container = FakeContainer("cid")
    stream_container.logs_error = RuntimeError("logs failed")
    stream_client.containers.by_id["cid"] = stream_container
    with pytest.raises(DockerError, match="Failed to open logs"):
        list(manager.stream_logs("cid"))

    stream_container.log_stream = FakeLogStream([])
    stream_container.wait_error = RuntimeError("wait failed")
    stream_client.containers.by_id["cid"] = stream_container
    with pytest.raises(DockerError, match="Failed waiting for container"):
        manager.wait_container("cid")


def test_cleanup_managed_containers_removes_all_and_continues_on_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients = install_fake_docker(monkeypatch)
    manager = DockerManager()
    main_client = clients[0]

    first = FakeContainer("cid-1")
    missing = FakeContainer("cid-2")
    missing.remove_error = NotFound("gone")
    broken = FakeContainer("cid-3")
    broken.remove_error = RuntimeError("busy")
    last = FakeContainer("cid-4")
    main_client.containers.list_result = [first, missing, broken, last]

    removed = manager.cleanup_managed_containers(
        {"dewcatcher.managed": "true", "dewcatcher.kind": "fgc"}
    )

    assert removed == ["cid-1", "cid-4"]
    assert main_client.containers.list_calls == [
        {
            "all": True,
            "filters": {"label": ["dewcatcher.managed=true", "dewcatcher.kind=fgc"]},
        }
    ]
    assert first.removed and last.removed
    assert not broken.removed

    main_client.containers.list_error = RuntimeError("proxy down")
    with pytest.raises(DockerError, match="Failed to list managed containers"):
        manager.cleanup_managed_containers({"dewcatcher.managed": "true"})


def test_create_container_adds_extra_mounts_and_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = install_fake_docker(monkeypatch)
    DockerManager().create_container(
        name="worker",
        image="i",
        command=None,
        environment={},
        host_data_path="/host/config",
        data_mount_path="/config",
        network="dewcatcher_net",
        labels={},
        extra_mounts=[
            BindMount("/host/cache", "/cache"),
            BindMount("/host/themes", "/themes", read_only=True),
        ],
        ports=[PublishedPort("127.0.0.1", 5800, 8080), PublishedPort("10.0.0.2", 5801, 8080)],
    )
    call = clients[0].api.create_calls[0]
    assert call["volumes"] == ["/config", "/cache", "/themes"]
    assert call["ports"] == [8080]
    host_config = call["host_config"]["HostConfig"]
    assert host_config["binds"] == [
        "/host/config:/config:rw",
        "/host/cache:/cache:rw",
        "/host/themes:/themes:ro",
    ]
    assert host_config["port_bindings"] == {8080: [("127.0.0.1", 5800), ("10.0.0.2", 5801)]}
