from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, model_validator


class StoreOut(BaseModel):
    id: str
    display_name: str
    enabled: bool
    needs_auth: bool
    last_run_at: datetime | None
    created_at: datetime
    updated_at: datetime


class StoreListResponse(BaseModel):
    items: list[StoreOut]
    total: int
    limit: int
    offset: int


class StoreUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None

    @model_validator(mode="after")
    def reject_null_enabled(self) -> StoreUpdate:
        if "enabled" in self.model_fields_set and self.enabled is None:
            raise ValueError("'enabled' cannot be null")
        return self
