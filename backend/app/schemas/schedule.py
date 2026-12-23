from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ScheduleOut(BaseModel):
    cron: str
    timezone: str
    next_run_at: datetime | None


class ScheduleUpdate(BaseModel):
    """An empty ``cron`` turns scheduled runs off."""

    model_config = ConfigDict(extra="forbid")

    cron: str | None = None
    timezone: str | None = None
