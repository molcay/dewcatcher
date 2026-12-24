from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import posixpath
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.config import Settings
from app.db import Database, utc_now_iso
from app.services.docker_client import (
    BindMount,
    ContainerInfo,
    DockerBackend,
    DockerError,
    PublishedPort,
)

logger = logging.getLogger(__name__)

_WORKER_COLUMNS = (
    "id, name, platform, container_id, status, desired_state, last_error, created_at, updated_at"
)
# Fingerprint of the options a container was created with.
_CONFIG_LABEL = "dewcatcher.config_hash"
_WORKER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BYTE_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmgt]?)i?b?$", re.IGNORECASE)
_BYTE_UNITS = {
    "": 1,
    "k": 1024,
    "m": 1024**2,
    "g": 1024**3,
    "t": 1024**4,
}

DropWorkerPlatform = Literal["twitch", "kick"]


class DropWorkerConfigError(RuntimeError):
    """The drop worker configuration file is missing required fields or malformed."""


class DropWorkerNotFoundError(LookupError):
    def __init__(self, worker_id: str) -> None:
        self.worker_id = worker_id
        super().__init__(f"Drop worker '{worker_id}' was not found")


def parse_byte_size(value: int | str) -> int:
    """Parse a Docker-style byte size such as ``256m`` into bytes."""
    if isinstance(value, bool):
        raise ValueError("shm_size must be a positive byte size")
    if isinstance(value, int):
        if value <= 0:
            raise ValueError("shm_size must be a positive byte size")
        return value
    if not isinstance(value, str):
        raise ValueError("shm_size must be an integer or a string such as '256m'")
    match = _BYTE_SIZE_RE.match(value.strip())
    if not match:
        raise ValueError(f"Invalid byte size: {value!r}")
    number = float(match.group(1))
    unit = match.group(2).lower()
    size = int(number * _BYTE_UNITS[unit])
    if size <= 0:
        raise ValueError("shm_size must be a positive byte size")
    return size


def _absolute_path(value: str) -> str:
    cleaned = value.strip()
    if not cleaned.startswith("/"):
        raise ValueError(f"Path must be absolute: {value!r}")
    return cleaned


class DropWorkerMount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host_path: str
    container_path: str
    read_only: bool = False

    @field_validator("host_path", "container_path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        cleaned = posixpath.normpath(_absolute_path(value))
        if ":" in cleaned:
            raise ValueError(f"Path can't contain ':': {value!r}")
        return cleaned

    @field_validator("container_path")
    @classmethod
    def validate_container_path(cls, value: str) -> str:
        if not value.strip("/"):
            raise ValueError("container_path can't be the container's root folder")
        return value


class DropWorkerPort(BaseModel):
    model_config = ConfigDict(extra="forbid")

    container_port: int = Field(ge=1, le=65535)
    host_port: int = Field(ge=1, le=65535)
    # Miner web pages often have no password, so only this machine can reach them by default.
    host_ip: str = "127.0.0.1"

    @field_validator("host_ip")
    @classmethod
    def validate_host_ip(cls, value: str) -> str:
        try:
            return str(ipaddress.ip_address(value.strip()))
        except ValueError:
            raise ValueError(f"host_ip must be an IP address: {value!r}") from None

    def conflicts_with(self, other: DropWorkerPort) -> bool:
        if self.host_port != other.host_port:
            return False
        return self.host_ip == other.host_ip or any(
            ipaddress.ip_address(port.host_ip).is_unspecified for port in (self, other)
        )


class DropWorkerDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = Field(min_length=1)
    platform: DropWorkerPlatform
    image: str = Field(min_length=1)
    host_data_path: str
    data_mount_path: str = "/data"
    extra_mounts: list[DropWorkerMount] = Field(default_factory=list)
    ports: list[DropWorkerPort] = Field(default_factory=list)
    internal_ui_port: int | None = Field(default=None, ge=1, le=65535)
    environment: dict[str, str] = Field(default_factory=dict)
    command: list[str] | None = None
    stop_timeout: int = Field(default=30, ge=1, le=600)
    init: bool = True
    shm_size: int | None = None

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not _WORKER_ID_RE.match(value):
            raise ValueError(
                "Worker id must start with a lowercase letter or digit and contain only "
                "lowercase letters, digits, '_' or '-' (max 64 characters)"
            )
        return value

    @field_validator("name", "image")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Value cannot be empty")
        return cleaned

    @field_validator("host_data_path", "data_mount_path")
    @classmethod
    def validate_absolute_path(cls, value: str) -> str:
        return _absolute_path(value)

    @field_validator("environment")
    @classmethod
    def validate_environment(cls, value: dict[str, str]) -> dict[str, str]:
        for key in value:
            if not _ENV_KEY_RE.match(key):
                raise ValueError(f"Invalid environment variable name: {key!r}")
        return value

    @field_validator("command")
    @classmethod
    def validate_command(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("command must be a non-empty list when provided")
        for part in value:
            if not isinstance(part, str):
                raise ValueError("command entries must be strings")
        return value

    @field_validator("shm_size", mode="before")
    @classmethod
    def normalize_shm_size(cls, value: Any) -> int | None:
        if value is None:
            return None
        try:
            return parse_byte_size(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def validate_unique_mounts(self) -> DropWorkerDefinition:
        seen = {posixpath.normpath(self.data_mount_path)}
        for mount in self.extra_mounts:
            if mount.container_path in seen:
                raise ValueError(f"Two folders are mounted at {mount.container_path!r}")
            seen.add(mount.container_path)
        return self


class DropWorkersConfigFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workers: list[DropWorkerDefinition] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_ids(self) -> DropWorkersConfigFile:
        seen: set[str] = set()
        for worker in self.workers:
            if worker.id in seen:
                raise ValueError(f"Duplicate drop worker id: {worker.id!r}")
            seen.add(worker.id)
        return self

    @model_validator(mode="after")
    def validate_unique_ports(self) -> DropWorkersConfigFile:
        used: list[DropWorkerPort] = []
        for worker in self.workers:
            for port in worker.ports:
                if any(port.conflicts_with(other) for other in used):
                    raise ValueError(f"Host port {port.host_port} is used more than once")
                used.append(port)
        return self


def load_drop_worker_definitions(path: Path) -> dict[str, DropWorkerDefinition]:
    """Load and validate worker definitions. A missing file means no workers."""
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise DropWorkerConfigError(f"Could not read drop worker config {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise DropWorkerConfigError(f"Invalid JSON in drop worker config {path}: {exc}") from exc
    try:
        parsed = DropWorkersConfigFile.model_validate(raw)
    except ValidationError as exc:
        raise DropWorkerConfigError(f"Invalid drop worker config {path}: {exc}") from exc
    return {worker.id: worker for worker in parsed.workers}


@dataclass(frozen=True, slots=True)
class _LiveStatus:
    docker_status: str
    running: bool
    exit_code: int | None = None
    uptime_seconds: int | None = None
    memory_usage_bytes: int | None = None
    memory_limit_bytes: int | None = None


def _parse_docker_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Docker timestamps can carry nanoseconds, which fromisoformat may reject.
    fractional = re.match(r"^(.*?\.\d{6})\d+(.*)$", text)
    if fractional:
        text = fractional.group(1) + fractional.group(2)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class DropWorkerService:
    """Supervises long-running Twitch/Kick drop miner containers."""

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        docker: DockerBackend,
        saved_options: Callable[[str], Mapping[str, str]] = lambda worker_id: {},
    ) -> None:
        self._settings = settings
        self._db = db
        self._docker = docker
        self._saved_options = saved_options
        self._definitions: dict[str, DropWorkerDefinition] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def definitions(self) -> dict[str, DropWorkerDefinition]:
        return dict(self._definitions)

    def _lock(self, worker_id: str) -> asyncio.Lock:
        lock = self._locks.get(worker_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[worker_id] = lock
        return lock

    def _container_name(self, worker_id: str) -> str:
        return f"{self._settings.drop_worker_container_prefix}-{worker_id}"

    async def initialize(self, *, reconcile: bool = True) -> None:
        """Load definitions, sync DB rows, and optionally reconcile containers."""
        definitions = await asyncio.to_thread(
            load_drop_worker_definitions,
            self._settings.drop_workers_file,
        )
        self._definitions = definitions
        stale_rows = await self._sync_rows(definitions)
        if not reconcile:
            return
        for stale in stale_rows:
            await self._remove_stale_worker(stale)
        for worker_id in definitions:
            async with self._lock(worker_id):
                try:
                    await self._reconcile_worker_locked(worker_id)
                except Exception:
                    logger.exception("Failed to reconcile drop worker %s on startup", worker_id)

    async def _sync_rows(
        self,
        definitions: dict[str, DropWorkerDefinition],
    ) -> list[dict[str, Any]]:
        now = utc_now_iso()
        async with self._db.connect() as conn:
            cursor = await conn.execute(f"SELECT {_WORKER_COLUMNS} FROM drop_workers")
            existing = {row["id"]: dict(row) for row in await cursor.fetchall()}
            await cursor.close()
            for worker in definitions.values():
                row = existing.get(worker.id)
                if row is None:
                    await conn.execute(
                        """
                        INSERT INTO drop_workers
                            (id, name, platform, container_id, status, desired_state,
                             last_error, created_at, updated_at)
                        VALUES (?, ?, ?, NULL, 'stopped', 'stopped', NULL, ?, ?)
                        """,
                        (worker.id, worker.name, worker.platform, now, now),
                    )
                elif row["name"] != worker.name or row["platform"] != worker.platform:
                    await conn.execute(
                        """
                        UPDATE drop_workers
                        SET name = ?, platform = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (worker.name, worker.platform, now, worker.id),
                    )
            stale_rows = [
                row for worker_id, row in existing.items() if worker_id not in definitions
            ]
            for row in stale_rows:
                await conn.execute("DELETE FROM drop_workers WHERE id = ?", (row["id"],))
            await conn.commit()
        return stale_rows

    async def _remove_stale_worker(self, row: dict[str, Any]) -> None:
        worker_id = row["id"]
        ref = row["container_id"] or self._container_name(worker_id)
        try:
            info = await asyncio.to_thread(self._docker.inspect_container, ref)
            if info is not None:
                if info.running:
                    await asyncio.to_thread(self._docker.stop_container, info.id, 30)
                await asyncio.to_thread(self._docker.remove_container, info.id)
        except Exception as exc:
            logger.warning(
                "Could not remove container for removed drop worker %s: %s",
                worker_id,
                exc,
            )

    async def _fetch_row(self, worker_id: str) -> dict[str, Any] | None:
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                f"SELECT {_WORKER_COLUMNS} FROM drop_workers WHERE id = ?",
                (worker_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
        return dict(row) if row is not None else None

    async def _require_row(self, worker_id: str) -> dict[str, Any]:
        row = await self._fetch_row(worker_id)
        if row is None:
            raise DropWorkerNotFoundError(worker_id)
        return row

    def _require_definition(self, worker_id: str) -> DropWorkerDefinition:
        definition = self._definitions.get(worker_id)
        if definition is None:
            raise DropWorkerNotFoundError(worker_id)
        return self._with_saved_options(definition)

    def _with_saved_options(self, definition: DropWorkerDefinition) -> DropWorkerDefinition:
        """Apply the options saved on the Settings page over the config file."""
        saved = self._saved_options(definition.id)
        updates: dict[str, Any] = {}
        if "TZ" in saved:
            environment = {k: v for k, v in definition.environment.items() if k != "TZ"}
            if saved["TZ"]:
                environment["TZ"] = saved["TZ"]
            updates["environment"] = environment
        if "stop_timeout" in saved:
            updates["stop_timeout"] = int(saved["stop_timeout"])
        return definition.model_copy(update=updates)

    def _container_options(self, definition: DropWorkerDefinition) -> dict[str, Any]:
        return {
            "name": self._container_name(definition.id),
            "image": definition.image,
            "command": definition.command,
            "environment": dict(definition.environment),
            "host_data_path": definition.host_data_path,
            "data_mount_path": definition.data_mount_path,
            "extra_mounts": [BindMount(**mount.model_dump()) for mount in definition.extra_mounts],
            "ports": [PublishedPort(**port.model_dump()) for port in definition.ports],
            "network": self._settings.dewcatcher_net_name,
            "tty": False,
            "init": definition.init,
            "shm_size": definition.shm_size,
            "stop_timeout": definition.stop_timeout,
        }

    def _config_hash(self, definition: DropWorkerDefinition) -> str:
        options = self._container_options(definition)
        text = json.dumps(options, sort_keys=True, default=asdict)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _is_outdated(self, info: ContainerInfo, definition: DropWorkerDefinition) -> bool:
        """Whether one of our containers was created with different options."""
        if info.labels.get("dewcatcher.managed") != "true":
            return False
        return info.labels.get(_CONFIG_LABEL) != self._config_hash(definition)

    async def _update_row(self, worker_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {"container_id", "status", "desired_state", "last_error"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Unsupported drop worker fields: {', '.join(sorted(unknown))}")
        assignments = [f"{key} = ?" for key in fields]
        params = [*fields.values(), utc_now_iso(), worker_id]
        assignments.append("updated_at = ?")
        async with self._db.connect() as conn:
            await conn.execute(
                f"UPDATE drop_workers SET {', '.join(assignments)} WHERE id = ?",
                params,
            )
            await conn.commit()
        row = await self._fetch_row(worker_id)
        if row is None:
            raise DropWorkerNotFoundError(worker_id)
        return row

    async def _inspect_ref(self, ref: str | None) -> ContainerInfo | None:
        if not ref:
            return None
        return await asyncio.to_thread(self._docker.inspect_container, ref)

    async def _inspect_safe(
        self,
        ref: str | None,
    ) -> tuple[ContainerInfo | None, str | None]:
        try:
            return await self._inspect_ref(ref), None
        except DockerError as exc:
            return None, str(exc)

    async def _start_locked(
        self,
        worker_id: str,
        row: dict[str, Any],
        definition: DropWorkerDefinition,
    ) -> None:
        await self._update_row(
            worker_id,
            status="starting",
            desired_state="running",
            last_error=None,
        )
        try:
            await asyncio.to_thread(self._docker.ensure_image, definition.image)
            info = await self._inspect_ref(row["container_id"])
            if info is None:
                # Adopt an existing container with the canonical name if the DB lost track.
                info = await self._inspect_ref(self._container_name(worker_id))
            if info is not None and self._is_outdated(info, definition):
                # Docker can't change these options on an existing container.
                logger.info("Recreating drop worker %s with its new configuration", worker_id)
                if info.running:
                    await asyncio.to_thread(
                        self._docker.stop_container, info.id, definition.stop_timeout
                    )
                await asyncio.to_thread(self._docker.remove_container, info.id)
                await self._update_row(worker_id, container_id=None)
                info = None
            if info is None:
                labels = {
                    "dewcatcher.managed": "true",
                    "dewcatcher.kind": "drop_worker",
                    "dewcatcher.worker_id": worker_id,
                    "dewcatcher.platform": definition.platform,
                    _CONFIG_LABEL: self._config_hash(definition),
                }
                container_id = await asyncio.to_thread(
                    self._docker.create_container,
                    labels=labels,
                    **self._container_options(definition),
                )
                await self._update_row(worker_id, container_id=container_id)
                await asyncio.to_thread(self._docker.start_container, container_id)
            else:
                if row["container_id"] != info.id:
                    await self._update_row(worker_id, container_id=info.id)
                if not info.running:
                    await asyncio.to_thread(self._docker.start_container, info.id)
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
            await self._update_row(
                worker_id,
                status="failed",
                desired_state="running",
                last_error=error,
            )
            raise
        await self._update_row(
            worker_id,
            status="running",
            desired_state="running",
            last_error=None,
        )

    async def _stop_locked(
        self,
        worker_id: str,
        row: dict[str, Any],
        definition: DropWorkerDefinition,
    ) -> None:
        await self._update_row(
            worker_id,
            status="stopping",
            desired_state="stopped",
            last_error=None,
        )
        try:
            info = await self._inspect_ref(row["container_id"])
            if info is None:
                info = await self._inspect_ref(self._container_name(worker_id))
            if info is None:
                await self._update_row(
                    worker_id,
                    container_id=None,
                    status="stopped",
                    desired_state="stopped",
                    last_error=None,
                )
                return
            if info.running:
                await asyncio.to_thread(
                    self._docker.stop_container,
                    info.id,
                    definition.stop_timeout,
                )
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
            await self._update_row(
                worker_id,
                status="failed",
                desired_state="stopped",
                last_error=error,
            )
            raise
        await self._update_row(
            worker_id,
            container_id=info.id,
            status="stopped",
            desired_state="stopped",
            last_error=None,
        )

    async def _reconcile_worker_locked(self, worker_id: str) -> None:
        row = await self._fetch_row(worker_id)
        if row is None:
            return
        definition = self._require_definition(worker_id)
        try:
            info = await self._inspect_ref(row["container_id"] or self._container_name(worker_id))
        except DockerError as exc:
            await self._update_row(worker_id, status="failed", last_error=str(exc))
            raise
        if row["desired_state"] == "running":
            if info is not None and row["container_id"] != info.id:
                await self._update_row(worker_id, container_id=info.id)
                row = await self._require_row(worker_id)
            try:
                await self._start_locked(worker_id, row, definition)
            except Exception:
                logger.exception("Could not restore drop worker %s on startup", worker_id)
            return

        if info is None:
            await self._update_row(
                worker_id,
                container_id=None,
                status="stopped",
                last_error=None,
            )
            return
        if info.running:
            try:
                await asyncio.to_thread(
                    self._docker.stop_container,
                    info.id,
                    definition.stop_timeout,
                )
            except Exception as exc:
                await self._update_row(
                    worker_id,
                    container_id=info.id,
                    status="failed",
                    desired_state="stopped",
                    last_error=str(exc) or exc.__class__.__name__,
                )
                raise
        await self._update_row(
            worker_id,
            container_id=info.id,
            status="stopped",
            desired_state="stopped",
            last_error=None,
        )

    async def _sync_status_with_docker(
        self,
        worker_id: str,
        row: dict[str, Any],
        info: ContainerInfo | None,
        inspect_error: str | None,
    ) -> dict[str, Any]:
        if inspect_error is not None:
            return row
        if info is None:
            updates: dict[str, Any] = {}
            if row["container_id"] is not None:
                updates["container_id"] = None
            if row["status"] in ("starting", "running", "stopping"):
                if row["desired_state"] == "running" and row["status"] != "stopping":
                    updates["status"] = "failed"
                    updates["last_error"] = "Container no longer exists"
                else:
                    updates["status"] = "stopped"
                    updates["last_error"] = None
            if updates:
                return await self._update_row(worker_id, **updates)
            return row

        updates = {}
        if row["container_id"] != info.id:
            updates["container_id"] = info.id
        if info.running:
            if row["status"] not in ("running", "failed"):
                updates["status"] = "running"
                updates["last_error"] = None
            elif row["status"] == "running" and row["last_error"] is not None:
                updates["last_error"] = None
        elif row["status"] in ("starting", "running", "stopping"):
            if row["status"] == "stopping" or row["desired_state"] == "stopped":
                updates["status"] = "stopped"
                updates["last_error"] = None
            elif info.exit_code is not None:
                updates["status"] = "failed"
                updates["last_error"] = f"Container exited with code {info.exit_code}"
            else:
                updates["status"] = "failed"
                updates["last_error"] = "Container is not running"
        if updates:
            return await self._update_row(worker_id, **updates)
        return row

    async def _live_status(
        self,
        info: ContainerInfo | None,
        inspect_error: str | None,
    ) -> _LiveStatus:
        if inspect_error is not None:
            return _LiveStatus(docker_status="unavailable", running=False)
        if info is None:
            return _LiveStatus(docker_status="missing", running=False)
        docker_status = info.status or ("running" if info.running else "exited")
        if not info.running:
            return _LiveStatus(
                docker_status=docker_status,
                running=False,
                exit_code=info.exit_code,
            )

        uptime_seconds: int | None = None
        started_at = _parse_docker_timestamp(info.started_at)
        if started_at is not None:
            uptime_seconds = max(0, int((datetime.now(UTC) - started_at).total_seconds()))
        memory_usage: int | None = None
        memory_limit: int | None = None
        try:
            stats = await asyncio.to_thread(self._docker.container_stats, info.id)
        except DockerError as exc:
            logger.debug("Could not read stats for drop worker container %s: %s", info.id, exc)
            stats = None
        if stats is not None:
            memory_usage = stats.memory_usage_bytes
            memory_limit = stats.memory_limit_bytes
        return _LiveStatus(
            docker_status=docker_status,
            running=True,
            exit_code=info.exit_code,
            uptime_seconds=uptime_seconds,
            memory_usage_bytes=memory_usage,
            memory_limit_bytes=memory_limit,
        )

    def _worker_out(
        self,
        row: dict[str, Any],
        live: _LiveStatus,
        info: ContainerInfo | None,
    ) -> dict[str, Any]:
        definition = self._require_definition(row["id"])
        web_page = next(
            (
                port
                for port in definition.ports
                if port.container_port == definition.internal_ui_port
            ),
            None,
        )
        return {
            "id": row["id"],
            "name": row["name"],
            "platform": row["platform"],
            "container_id": row["container_id"],
            "status": row["status"],
            "desired_state": row["desired_state"],
            "last_error": row["last_error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "docker_status": live.docker_status,
            "running": live.running,
            "exit_code": live.exit_code,
            "uptime_seconds": live.uptime_seconds,
            "memory_usage_bytes": live.memory_usage_bytes,
            "memory_limit_bytes": live.memory_limit_bytes,
            "web_page": web_page and {"host_ip": web_page.host_ip, "port": web_page.host_port},
            "restart_needed": bool(
                info is not None and info.running and self._is_outdated(info, definition)
            ),
        }

    async def _describe_locked(self, worker_id: str) -> dict[str, Any]:
        row = await self._require_row(worker_id)
        ref = row["container_id"] or self._container_name(worker_id)
        info, inspect_error = await self._inspect_safe(ref)
        row = await self._sync_status_with_docker(worker_id, row, info, inspect_error)
        live = await self._live_status(info, inspect_error)
        return self._worker_out(row, live, info)

    async def get_worker(self, worker_id: str) -> dict[str, Any]:
        async with self._lock(worker_id):
            row = await self._fetch_row(worker_id)
            if row is None:
                raise DropWorkerNotFoundError(worker_id)
            return await self._describe_locked(worker_id)

    async def list_workers(
        self,
        *,
        platform: str | None = None,
        worker_status: str | None = None,
    ) -> list[dict[str, Any]]:
        async with self._db.connect() as conn:
            cursor = await conn.execute("SELECT id FROM drop_workers ORDER BY created_at, rowid")
            worker_ids = [row["id"] for row in await cursor.fetchall()]
            await cursor.close()

        items: list[dict[str, Any]] = []
        for worker_id in worker_ids:
            async with self._lock(worker_id):
                row = await self._fetch_row(worker_id)
                if row is None:
                    continue
                described = await self._describe_locked(worker_id)
            if platform is not None and described["platform"] != platform:
                continue
            if worker_status is not None and described["status"] != worker_status:
                continue
            items.append(described)
        return items

    async def start_worker(self, worker_id: str) -> dict[str, Any]:
        async with self._lock(worker_id):
            row = await self._require_row(worker_id)
            definition = self._require_definition(worker_id)
            await self._start_locked(worker_id, row, definition)
            return await self._describe_locked(worker_id)

    async def stop_worker(self, worker_id: str) -> dict[str, Any]:
        async with self._lock(worker_id):
            row = await self._require_row(worker_id)
            definition = self._require_definition(worker_id)
            await self._stop_locked(worker_id, row, definition)
            return await self._describe_locked(worker_id)

    async def restart_worker(self, worker_id: str) -> dict[str, Any]:
        async with self._lock(worker_id):
            row = await self._require_row(worker_id)
            definition = self._require_definition(worker_id)
            await self._stop_locked(worker_id, row, definition)
            row = await self._require_row(worker_id)
            await self._start_locked(worker_id, row, definition)
            return await self._describe_locked(worker_id)
