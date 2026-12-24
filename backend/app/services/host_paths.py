"""Where Dewcatcher's own data folder is on the Docker host, for mounting parts of it."""

from __future__ import annotations

import socket
from pathlib import Path

from app.config import Settings
from app.services.docker_client import DockerBackend, DockerError

# Where docker-compose.yml mounts the data folder.
_OWN_DATA_PATH = "/app/data"


def host_data_folder(settings: Settings, docker: DockerBackend, name: str) -> str:
    """Create a folder inside the data folder and return its path on the Docker host."""
    folder = settings.data_dir / name
    folder.mkdir(parents=True, exist_ok=True)
    source = docker.mount_source(socket.gethostname(), _OWN_DATA_PATH)
    if source is not None:
        return f"{source.rstrip('/')}/{name}"
    if Path("/.dockerenv").exists():
        raise DockerError(
            f"Can't find where {_OWN_DATA_PATH} is on this server. "
            "Keep the ./data folder mounted in docker-compose.yml."
        )
    return str(folder.resolve())


def host_fgc_folder(settings: Settings, docker: DockerBackend) -> str:
    if settings.host_fgc_data_path.strip():
        return settings.validate_host_fgc_data_path()
    return host_data_folder(settings, docker, "fgc")
