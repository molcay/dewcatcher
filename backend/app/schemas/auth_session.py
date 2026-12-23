from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AuthSessionStatus = Literal["starting", "active", "closing", "closed", "expired", "failed"]


class LoginRequest(BaseModel):
    """Size of the remote screen, so it can match the window it is shown in."""

    model_config = ConfigDict(extra="forbid")

    width: int = Field(ge=800, le=3840)
    height: int = Field(ge=500, le=2160)


class AuthSessionOut(BaseModel):
    id: str
    store_id: str
    container_id: str | None
    status: AuthSessionStatus
    created_at: datetime
    expires_at: datetime
    closed_at: datetime | None
    websockify_path: str
    vnc_password: str | None


class AuthSessionCloseOut(AuthSessionOut):
    verification_run_id: str | None


class AuthSessionListResponse(BaseModel):
    items: list[AuthSessionOut]
    total: int
    limit: int
    offset: int
