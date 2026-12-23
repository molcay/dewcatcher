from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

DropWorkerPlatform = Literal["twitch", "kick"]
DropWorkerStatus = Literal["stopped", "starting", "running", "stopping", "failed"]
DropWorkerDesiredState = Literal["running", "stopped"]


class DropWorkerWebPage(BaseModel):
    host_ip: str
    port: int


class DropWorkerOut(BaseModel):
    id: str
    name: str
    platform: DropWorkerPlatform
    container_id: str | None
    status: DropWorkerStatus
    desired_state: DropWorkerDesiredState
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    docker_status: str
    running: bool
    exit_code: int | None
    uptime_seconds: int | None
    memory_usage_bytes: int | None
    memory_limit_bytes: int | None
    web_page: DropWorkerWebPage | None
    restart_needed: bool


class DropWorkerListResponse(BaseModel):
    items: list[DropWorkerOut]
    total: int
    limit: int
    offset: int
