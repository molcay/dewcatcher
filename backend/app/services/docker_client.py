from __future__ import annotations

import io
import logging
import socket
import tarfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import docker
from docker.errors import ImageNotFound, NotFound
from docker.models.containers import Container

logger = logging.getLogger(__name__)


class DockerError(RuntimeError):
    """A Docker API operation failed or the backend is unavailable."""


@dataclass(frozen=True, slots=True)
class ContainerInfo:
    id: str
    name: str
    status: str
    running: bool
    exit_code: int | None
    started_at: str | None
    finished_at: str | None
    labels: dict[str, str]
    network_ips: dict[str, str]


@dataclass(frozen=True, slots=True)
class ContainerStats:
    memory_usage_bytes: int | None
    memory_limit_bytes: int | None


@dataclass(frozen=True, slots=True)
class BindMount:
    host_path: str
    container_path: str
    read_only: bool = False


@dataclass(frozen=True, slots=True)
class PublishedPort:
    host_ip: str
    host_port: int
    container_port: int


class DockerBackend(Protocol):
    def ensure_image(self, image: str) -> bool: ...

    def update_image(self, image: str) -> str | None: ...

    def remove_image(self, image_id: str) -> None: ...

    def read_file(self, container_id: str, path: str) -> bytes | None: ...

    def mount_source(self, container_ref: str, container_path: str) -> str | None: ...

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
    ) -> str: ...

    def start_container(self, container_id: str) -> None: ...

    def stop_container(self, container_id: str, timeout: int = 10) -> None: ...

    def stream_logs(self, container_id: str) -> Iterator[bytes]: ...

    def wait_container(self, container_id: str) -> int: ...

    def remove_container(self, container_id: str) -> None: ...

    def cleanup_managed_containers(self, labels: dict[str, str]) -> list[str]: ...

    def inspect_container(self, container_ref: str) -> ContainerInfo | None: ...

    def container_stats(self, container_id: str) -> ContainerStats | None: ...

    def probe_tcp(self, host: str, port: int, timeout: float = 0.5) -> bool: ...


def _normalize_docker_time(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.startswith("0001-01-01"):
        return None
    return text


def _parse_optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _build_container_info(container: Any) -> ContainerInfo:
    attrs: dict[str, Any] = getattr(container, "attrs", None) or {}
    state: dict[str, Any] = attrs.get("State") or {}
    status = str(state.get("Status") or state.get("status") or "unknown")
    running = bool(state.get("Running", status == "running"))

    config: dict[str, Any] = attrs.get("Config") or {}
    labels = config.get("Labels") or {}
    if not isinstance(labels, dict):
        labels = {}

    network_settings: dict[str, Any] = attrs.get("NetworkSettings") or {}
    networks = network_settings.get("Networks") or {}
    network_ips: dict[str, str] = {}
    if isinstance(networks, dict):
        for network_name, network in networks.items():
            if not isinstance(network, dict):
                continue
            ip_address = network.get("IPAddress")
            if isinstance(ip_address, str) and ip_address:
                network_ips[str(network_name)] = ip_address

    return ContainerInfo(
        id=str(attrs.get("Id") or getattr(container, "id", "")),
        name=str(attrs.get("Name") or getattr(container, "name", "") or "").lstrip("/"),
        status=status,
        running=running,
        exit_code=_parse_optional_int(state.get("ExitCode")),
        started_at=_normalize_docker_time(state.get("StartedAt")),
        finished_at=_normalize_docker_time(state.get("FinishedAt")),
        labels={str(key): str(value) for key, value in labels.items()},
        network_ips=network_ips,
    )


class DockerManager:
    """Thin docker-py adapter that talks to the Docker socket proxy."""

    def __init__(self, *, api_version: str = "1.44", timeout: int = 30) -> None:
        self._client: docker.DockerClient | None = None
        self._stream_client: docker.DockerClient | None = None
        self._init_error: str | None = None
        try:
            # Passing an explicit API version avoids GET /version, which the
            # restricted socket proxy does not expose.
            self._client = docker.from_env(version=api_version, timeout=timeout)
            # Log following can stay quiet for minutes (for example during a VNC
            # login wait), and container wait blocks until exit. Keep the connect
            # timeout but disable the read timeout for these long-lived calls.
            self._stream_client = docker.from_env(
                version=api_version,
                timeout=(timeout, None),
            )
        except Exception as exc:
            self._init_error = f"Docker client initialization failed: {exc}"

    def _client_or_raise(self) -> docker.DockerClient:
        if self._client is None:
            raise DockerError(self._init_error or "Docker client is unavailable")
        return self._client

    def _stream_client_or_raise(self) -> docker.DockerClient:
        if self._stream_client is None:
            raise DockerError(self._init_error or "Docker client is unavailable")
        return self._stream_client

    def _get_container(self, container_id: str, *, streaming: bool = False) -> Container:
        client = self._stream_client_or_raise() if streaming else self._client_or_raise()
        try:
            return client.containers.get(container_id)
        except DockerError:
            raise
        except Exception as exc:
            raise DockerError(f"Failed to look up container {container_id}: {exc}") from exc

    def ensure_image(self, image: str) -> bool:
        """Return True when the image had to be pulled, False when already present."""
        client = self._client_or_raise()
        try:
            client.images.get(image)
            return False
        except ImageNotFound:
            pass
        except Exception as exc:
            raise DockerError(f"Failed to inspect image {image}: {exc}") from exc

        try:
            client.images.pull(image)
            return True
        except Exception as exc:
            raise DockerError(f"Failed to pull image {image}: {exc}") from exc

    def update_image(self, image: str) -> str | None:
        """Pull the newest version. Return the ID of the image it replaced, if any."""
        client = self._client_or_raise()
        try:
            try:
                previous = client.images.get(image).id
            except ImageNotFound:
                previous = None
            current = client.images.pull(image).id
        except Exception as exc:
            raise DockerError(f"Failed to update image {image}: {exc}") from exc
        return previous if previous != current else None

    def remove_image(self, image_id: str) -> None:
        try:
            self._client_or_raise().images.remove(image_id)
        except ImageNotFound:
            return
        except DockerError:
            raise
        except Exception as exc:
            raise DockerError(f"Failed to remove image {image_id}: {exc}") from exc

    def read_file(self, container_id: str, path: str) -> bytes | None:
        """Copy one file out of a container, running or not. None when it doesn't exist."""
        client = self._client_or_raise()
        try:
            stream, _ = client.containers.get(container_id).get_archive(path)
            with tarfile.open(fileobj=io.BytesIO(b"".join(stream))) as archive:
                member = archive.next()
                source = archive.extractfile(member) if member is not None else None
                return source.read() if source is not None else None
        except NotFound:
            return None
        except Exception as exc:
            raise DockerError(f"Failed to read {path} from {container_id}: {exc}") from exc

    def mount_source(self, container_ref: str, container_path: str) -> str | None:
        """Host folder behind a container's mount. None without that container or mount."""
        try:
            container = self._client_or_raise().containers.get(container_ref)
        except NotFound:
            return None
        except DockerError:
            raise
        except Exception as exc:
            raise DockerError(f"Failed to inspect container {container_ref}: {exc}") from exc
        for mount in container.attrs.get("Mounts") or []:
            if mount.get("Destination") == container_path:
                return mount.get("Source")
        return None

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
        client = self._client_or_raise()
        uses_extended_options = (
            stop_timeout is not None
            or init
            or shm_size is not None
            or data_mount_path != "/fgc/data"
            or not tty
            or bool(extra_mounts)
            or bool(ports)
            or run_as is not None
            or bool(tmpfs)
            or seccomp_profile is not None
        )
        if not uses_extended_options:
            # Keep the high-level helper for plain FGC run containers. It does not
            # accept the extended HostConfig options such as stop_timeout, which
            # are only needed by login and drop-worker containers.
            try:
                container = client.containers.create(
                    image=image,
                    name=name,
                    command=command,
                    environment=environment,
                    volumes={host_data_path: {"bind": data_mount_path, "mode": "rw"}},
                    network=network,
                    labels=labels,
                    tty=tty,
                    stdin_open=False,
                )
                return container.id
            except DockerError:
                raise
            except Exception as exc:
                raise DockerError(f"Failed to create FGC container: {exc}") from exc

        mounts = [BindMount(host_data_path, data_mount_path), *extra_mounts]
        host_config_kwargs: dict[str, Any] = {
            "binds": [
                f"{mount.host_path}:{mount.container_path}:{'ro' if mount.read_only else 'rw'}"
                for mount in mounts
            ],
            "network_mode": network,
        }
        if ports:
            port_bindings: dict[int, list[tuple[str, int]]] = {}
            for port in ports:
                port_bindings.setdefault(port.container_port, []).append(
                    (port.host_ip, port.host_port)
                )
            host_config_kwargs["port_bindings"] = port_bindings
        if init:
            host_config_kwargs["init"] = True
        if shm_size is not None:
            host_config_kwargs["shm_size"] = shm_size
        if run_as is not None:
            # Long-running and exposed to the internet, so it gets as few rights as possible.
            host_config_kwargs.update(
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                restart_policy={"Name": "unless-stopped"},
            )
        if tmpfs:
            host_config_kwargs["tmpfs"] = tmpfs
        if seccomp_profile is not None:
            # Docker wants the contents of the profile here, not a path.
            host_config_kwargs.setdefault("security_opt", []).append(f"seccomp={seccomp_profile}")
        try:
            host_config = client.api.create_host_config(**host_config_kwargs)
            networking_config = client.api.create_networking_config(
                {network: client.api.create_endpoint_config()}
            )
            create_kwargs: dict[str, Any] = {
                "image": image,
                "name": name,
                "command": command,
                "environment": environment,
                "volumes": [mount.container_path for mount in mounts],
                "labels": labels,
                "tty": tty,
                "stdin_open": False,
                "host_config": host_config,
                "networking_config": networking_config,
            }
            if ports:
                create_kwargs["ports"] = sorted({port.container_port for port in ports})
            if run_as is not None:
                create_kwargs["user"] = run_as
            if stop_timeout is not None:
                create_kwargs["stop_timeout"] = stop_timeout
            response = client.api.create_container(**create_kwargs)
            return str(response["Id"])
        except DockerError:
            raise
        except Exception as exc:
            raise DockerError(f"Failed to create container: {exc}") from exc

    def start_container(self, container_id: str) -> None:
        try:
            container = self._get_container(container_id)
            container.start()
        except DockerError:
            raise
        except Exception as exc:
            raise DockerError(f"Failed to start container {container_id}: {exc}") from exc

    def stop_container(self, container_id: str, timeout: int = 10) -> None:
        client = self._client_or_raise()
        try:
            container = client.containers.get(container_id)
            container.stop(timeout=timeout)
        except NotFound:
            return
        except Exception as exc:
            raise DockerError(f"Failed to stop container {container_id}: {exc}") from exc

    def stream_logs(self, container_id: str) -> Iterator[bytes]:
        try:
            container = self._get_container(container_id, streaming=True)
            stream = container.logs(stream=True, follow=True)
        except DockerError:
            raise
        except Exception as exc:
            raise DockerError(f"Failed to open logs for container {container_id}: {exc}") from exc

        try:
            for chunk in stream:
                if isinstance(chunk, bytes):
                    yield chunk
                else:
                    yield str(chunk).encode("utf-8", errors="replace")
        except Exception as exc:
            raise DockerError(f"Log stream failed for container {container_id}: {exc}") from exc
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def wait_container(self, container_id: str) -> int:
        container = self._get_container(container_id, streaming=True)
        try:
            result = container.wait()
        except Exception as exc:
            raise DockerError(f"Failed waiting for container {container_id}: {exc}") from exc
        if isinstance(result, dict):
            return int(result.get("StatusCode", 1))
        return int(result)

    def remove_container(self, container_id: str) -> None:
        try:
            container = self._client_or_raise().containers.get(container_id)
            container.remove(force=True)
        except DockerError, NotFound:
            return
        except Exception as exc:
            raise DockerError(f"Failed to remove container {container_id}: {exc}") from exc

    def cleanup_managed_containers(self, labels: dict[str, str]) -> list[str]:
        client = self._client_or_raise()
        label_filters = [f"{key}={value}" for key, value in labels.items()]
        try:
            containers = client.containers.list(all=True, filters={"label": label_filters})
        except Exception as exc:
            raise DockerError(f"Failed to list managed containers: {exc}") from exc

        removed: list[str] = []
        for container in containers:
            try:
                container.remove(force=True)
                removed.append(container.id)
            except NotFound:
                continue
            except Exception:
                logger.exception("Failed to remove managed container %s", container.id)
        return removed

    def inspect_container(self, container_ref: str) -> ContainerInfo | None:
        client = self._client_or_raise()
        try:
            container = client.containers.get(container_ref)
        except NotFound:
            return None
        except Exception as exc:
            raise DockerError(f"Failed to inspect container {container_ref}: {exc}") from exc
        return _build_container_info(container)

    def container_stats(self, container_id: str) -> ContainerStats | None:
        client = self._client_or_raise()
        try:
            container = client.containers.get(container_id)
        except NotFound:
            return None
        except Exception as exc:
            raise DockerError(f"Failed to look up container {container_id}: {exc}") from exc

        attrs: dict[str, Any] = getattr(container, "attrs", None) or {}
        state = attrs.get("State") or {}
        if state.get("Running") is False:
            return None
        try:
            raw = container.stats(stream=False, one_shot=True)
        except Exception as exc:
            raise DockerError(f"Failed to read stats for container {container_id}: {exc}") from exc
        if not isinstance(raw, dict):
            return None
        memory_stats = raw.get("memory_stats") or {}
        if not isinstance(memory_stats, dict):
            memory_stats = {}
        return ContainerStats(
            memory_usage_bytes=_parse_optional_int(memory_stats.get("usage")),
            memory_limit_bytes=_parse_optional_int(memory_stats.get("limit")),
        )

    def probe_tcp(self, host: str, port: int, timeout: float = 0.5) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False
