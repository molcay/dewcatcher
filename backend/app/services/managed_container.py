"""A long-running container that Dewcatcher creates, replaces and keeps running."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.services.docker_client import ContainerInfo, DockerBackend

_CONFIG_LABEL = "dewcatcher.config_hash"


class ManagedContainer:
    def __init__(
        self, docker: DockerBackend, *, name: str, kind: str, network: str, stop_seconds: int
    ) -> None:
        self._docker = docker
        self._name = name
        self._kind = kind
        self._network = network
        self._stop_seconds = stop_seconds
        self._lock = asyncio.Lock()

    async def _inspect(self) -> ContainerInfo | None:
        return await asyncio.to_thread(self._docker.inspect_container, self._name)

    async def address(self) -> str | None:
        """Its address on Dewcatcher's network, while it is running."""
        info = await self._inspect()
        if info is None or not info.running:
            return None
        return info.network_ips.get(self._network)

    async def ensure(
        self, wanted: Callable[[], bool], options: Callable[[], Awaitable[dict[str, Any]]]
    ) -> None:
        """Create, replace, or start the container so it matches these options."""
        async with self._lock:
            if not wanted():
                return
            config = {"network": self._network, **await options()}
            config_hash = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
            info = await self._inspect()
            if info is not None and info.labels.get(_CONFIG_LABEL) != config_hash:
                # Pull first, so a failed download leaves the old container running.
                await asyncio.to_thread(self._docker.ensure_image, config["image"])
                await asyncio.to_thread(self._docker.stop_container, info.id, self._stop_seconds)
                await asyncio.to_thread(self._docker.remove_container, info.id)
                info = None
            if info is None:
                await asyncio.to_thread(self._docker.ensure_image, config["image"])
                container_id = await asyncio.to_thread(
                    lambda: self._docker.create_container(
                        name=self._name,
                        command=None,
                        tty=False,
                        labels={
                            "dewcatcher.managed": "true",
                            "dewcatcher.kind": self._kind,
                            _CONFIG_LABEL: config_hash,
                        },
                        **config,
                    )
                )
                await asyncio.to_thread(self._docker.start_container, container_id)
            elif not info.running and info.status != "restarting":
                await asyncio.to_thread(self._docker.start_container, info.id)

    async def stop(self) -> None:
        async with self._lock:
            info = await self._inspect()
            if info is not None:
                await asyncio.to_thread(self._docker.stop_container, info.id, self._stop_seconds)
