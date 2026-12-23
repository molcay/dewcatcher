from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

NotificationEvent = Literal[
    "claims", "run_failed", "auth_required", "drops", "miner_login", "miner_down", "test"
]
NotificationChannel = Literal["ntfy", "discord", "webhook"]
NotificationDeliveryStatus = Literal["sent", "failed"]


class NotificationChannelOut(BaseModel):
    name: NotificationChannel
    configured: bool
    description: str


class NotificationStatusOut(BaseModel):
    enabled: bool
    active: bool
    channels: list[NotificationChannelOut]
    events: list[str]


class NotificationDeliveryOut(BaseModel):
    id: int
    event: str
    channel: NotificationChannel
    store_id: str | None
    run_id: str | None
    title: str
    message: str
    status: NotificationDeliveryStatus
    error: str | None
    created_at: datetime


class NotificationDeliveryListResponse(BaseModel):
    items: list[NotificationDeliveryOut]
    total: int
    limit: int
    offset: int


class NotificationTestOut(BaseModel):
    total: int
    sent: int
    failed: int
    results: list[NotificationDeliveryOut]
