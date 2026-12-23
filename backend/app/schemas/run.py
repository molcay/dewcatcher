from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RunTrigger = Literal["manual", "scheduled", "post_login"]
RunStatus = Literal["queued", "running", "succeeded", "needs_auth", "failed", "cancelled"]


class RunStoreOut(BaseModel):
    store_id: str
    status: RunStatus


class RunOut(BaseModel):
    id: str
    stores: list[RunStoreOut]
    trigger: RunTrigger
    status: RunStatus
    container_id: str | None
    exit_code: int | None
    error: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class RunListResponse(BaseModel):
    items: list[RunOut]
    total: int
    limit: int
    offset: int


class RunCreate(BaseModel):
    """Without ``store_ids``, the run covers every enabled store."""

    model_config = ConfigDict(extra="forbid")

    store_ids: list[str] | None = Field(default=None, min_length=1)
